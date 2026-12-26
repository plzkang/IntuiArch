"""Reproduce T09 controls with Debian's libaom 3.12.1 scalar entry points.

Set INTUIARCH_LIBAOM_STATIC to usr/lib/x86_64-linux-gnu/libaom.a from
https://deb.debian.org/debian/pool/main/a/aom/libaom-dev_3.12.1-1+deb13u1_amd64.deb
(package SHA-256 8cb41e9b8eb0b0b0f116c19e46328f6fa9a7d9df224310960a013ebb2ed8d311).
No download, installation or third-party library is required for normal replay.
"""
from hashlib import sha256
import os
from pathlib import Path
from struct import pack
import subprocess
from tempfile import TemporaryDirectory
import unittest

from intuiarch.contracts import t09

AOM = os.environ.get("INTUIARCH_LIBAOM_STATIC")
ARCHIVE = "2439bcd7482747c2db3efda7595898c62cdb578fe791dac121de24c5311ffdc6"
# The library's high-bit-depth internal ABI uses half-addressed pointers.
_ADAPTER = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
typedef struct {int r0, r1;} rounds;
typedef void filter(void*, int, const uint16_t*,int,int,int,int,int,int,int,int);
extern filter cdef_filter_16_0_c,cdef_filter_16_1_c,cdef_filter_16_2_c,cdef_filter_16_3_c;
extern int cdef_find_dir_c(const uint16_t*,int,int32_t*,int);
extern int av1_apply_selfguided_restoration_c(const uint8_t*,int,int,int,int,
    const int*,uint8_t*,int,int32_t*,int,int);
extern void av1_highbd_wiener_convolve_add_src_c(const uint8_t*,ptrdiff_t,uint8_t*,ptrdiff_t,
    const int16_t*,int,const int16_t*,int,int,int,const rounds*,int);
static uint16_t src[144*80],dst[4096];
static int32_t tmp[500000];
static int16_t taps[8] __attribute__((aligned(256)));
int main(void) {
    int h[8];
    filter* f[4]={cdef_filter_16_0_c,cdef_filter_16_1_c,cdef_filter_16_2_c,cdef_filter_16_3_c};
    while(fread(h,sizeof h,1,stdin)) {
        int mode=h[0],w=h[1],n=h[2],p=h[3],s=h[4],d=h[5],damp=h[6],sub=h[7];
        int b=mode==1?2:3;
        for(int y=0;y<n+2*b;y++)
            if(fread(src+y*144,2,w+2*b,stdin)!=(size_t)(w+2*b))return 3;
        uint16_t *origin=src+145*b;
        uint8_t *in=(uint8_t*)((uintptr_t)origin>>1), *out=(uint8_t*)((uintptr_t)dst>>1);
        if(mode==1){
            if(!sub){
                int32_t v;
                int dir=cdef_find_dir_c(origin,144,&v,2);
                fwrite(&dir,4,1,stdout);fwrite(&v,4,1,stdout);
            }
            f[(!s)+2*(!p)](dst,w,origin,p,s,d,damp,damp,2,w,n);
        } else if(mode==2) {
            const rounds r={3,11};
            taps[0]=taps[6]=1-sub;taps[1]=taps[5]=-4;taps[2]=taps[4]=12;
            taps[3]=-18+2*sub;
            av1_highbd_wiener_convolve_add_src_c(in,144,out,w,taps,16,taps,16,w,n,&r,10);
        } else {
            int xqd[]={-12,32};
            if(av1_apply_selfguided_restoration_c(in,w,n,144,4,xqd,out,w,tmp,10,1))return 4;
        }
        fwrite(dst,2,w*n,stdout);
    }
    return 0;
}
"""


def _words(values):
    return pack(f"<{len(values)}H", *values)


def controls(case):
    """Emit native calls and independent integer results for each block and stripe."""
    requests, expected = bytearray(), bytearray()
    # Raw samples, luma (direction, variance) pairs, CDEF, restored samples.
    stages = [sha256() for _ in range(4)]
    directions = {}
    for w,h,sub,raw,modes,strengths in t09._pixels(case):
        enhanced = t09.cdef(w,h,sub,raw,strengths,directions)
        stages[0].update(_words(raw))
        stages[2].update(_words(enhanced))
        size = 8 >> sub
        for y in range(0,h,size):
            for x in range(0,w,size):
                d,v = directions[y//size,x//size]
                if not sub:
                    pair = pack("<ii",d,v)
                    expected.extend(pair)
                    stages[1].update(pair)
                d,p,s,damp = t09._params(d,v,*strengths[y*w+x],sub)
                requests.extend(pack("<8i",1,size,size,p,s,d,damp,sub))
                requests.extend(_words([raw[j*w+i] if 0 <= j<h and 0 <= i<w else 16384
                                        for j in range(y-2,y+size+2) for i in range(x-2,x+size+2)]))
                for j in range(y,y+size):
                    expected.extend(_words(enhanced[j*w+x:j*w+x+size]))
        boundaries = (0,56>>sub,120>>sub,h)
        for top,bottom in zip(boundaries,boundaries[1:]):
            rows = t09.stripe(raw,enhanced,w,h,top,bottom)
            result = t09.restore(rows,modes[top*w:bottom*w],sub)
            stages[3].update(_words(result))
            for x in range(0,w,64>>sub):
                mode = modes[top*w+x]
                if mode < 2:
                    continue
                width = min(64>>sub,w-x)
                requests.extend(pack("<8i",mode,width,bottom-top,0,0,0,0,sub))
                for row in rows:
                    requests.extend(_words(row[x:x+width+6]))
                for j in range(bottom-top):
                    expected.extend(_words(result[j*w+x:j*w+x+width]))
    return requests,expected,[h.hexdigest() for h in stages]


class AV1Scalar(unittest.TestCase):
    def test_checked_stage_hashes(self):
        self.assertEqual(controls(t09.make_case("switch",7))[2], [
            "98255b102cc467250da5076859614c809d024267927ed16b5e004b3105dd5a44",
            "1647cc42058846ca9a82e7e041dd81c8298331d8960beee35c2cac91330d1b43",
            "ae5b282c416d93950ec28f39792cd8723cfcde7747ae245f5c3da8cf7d892233",
            "b48f4a19617406b89876d2a46013d0bd45a74fdfed4c15565bcb7568b448a995",
        ])

    @unittest.skipUnless(AOM, "optional libaom static scalar verification")
    def test_scalar(self):
        self.assertEqual(sha256(Path(AOM).read_bytes()).hexdigest(),ARCHIVE)
        with TemporaryDirectory() as temp:
            exe = Path(temp) / "aom_control"
            subprocess.run(["cc","-x","c","-","-x","none",AOM,"-lm","-pthread","-o",exe],
                           input=_ADAPTER.encode(),check=True)
            for family in t09.FAMILIES:
                request,expected,_ = controls(t09.make_case(family,7))
                actual = subprocess.check_output([exe],input=request)
                self.assertEqual(len(actual),len(expected))
                for i,(a,b) in enumerate(zip(actual,expected)):
                    if a!=b:
                        self.fail(f"scalar difference at byte {i}: {a} vs {b}")
