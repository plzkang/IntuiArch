"""Compile a single flattened IHP gate netlist into four-state event primitives.

Only recognized connected logic is accepted. No optimization drops any pin.
All generated files live in the current directory.
"""
from pathlib import Path
from hashlib import sha256
from itertools import chain
import json
import re
import struct
import sys


# The DUT uses IHP functional, zero-delay SRAM views. The native transition
# function must be reviewed anew if *any* of the source models changes.
SRAM_MODELS = {
    "core.v": "d0a6258f8e9c93d1d5b1f78c0a1d66f30d28b1ad8037e5e07f53d1a4e3670b12",
    "RM_IHPSG13_1P_64x64_c2_bm_bist.v": "85b38148ba6a455b22ff93a5290f7bd366395033c33956d0a9e2fd5f16fef59c",
    "RM_IHPSG13_1P_256x32_c2_bm_bist.v": "074beaf0e84f5ed4f770b2304cf1907a2252ac20d550b8a219c7df1278687bb2",
    "RM_IHPSG13_1P_512x64_c2_bm_bist.v": "8aab6b018ab7dd90014fede340923bac537f610b9c2d9a082ab1c2d953b118c7",
    "RM_IHPSG13_1P_1024x64_c2_bm_bist.v": "158caff4bb375d802e9446110325b96151192e7e1f1adc4b287f5c3a6609238b",
}
# Yosys 0.33 and 0.52 produce identical supported models apart from
# argument order and the order of independent continuous assignments.
CELL_SET = "1e43913bc84872786a8622d95dccf1485d63cf8bc5aa94f387c1061eb59b08ee"


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def digest(f):
    return sha256(f.read_bytes()).hexdigest()


def model_data(text):
    models = {}
    signatures = {}
    seen = set()
    for name, ports, body in re.findall(r'module\s+(\w+)\s*\(([^;]*)\);(.*?)endmodule',text,re.S):
        require(name not in seen, "duplicate model " + name)
        seen.add(name)
        if (name.startswith(("sg13g2_sighold", "sg13g2_ebuf", "sg13g2_einv"))
                or '?' in body or ('always' in body and not re.fullmatch('sg13g2_dfrbpq?_[12]',name))):
            continue
        signatures[name] = [sorted(map(str.strip, ports.split(','))),
                            sorted(map(str.strip, body.split(';')))]
        decl = re.findall(r'\b(?:wire|reg)\s+(\w+);',body)
        pins = re.findall(r'\b(?:input|output)\s+(\w+);',body)
        ops = []
        if 'always' in body:
            require('always @(posedge CLK, negedge RESET_B)' in body and
                    "if (!RESET_B) IQ <= 1'b0;" in body and 'else IQ <= D;' in body,name)
            ops.append((6,'IQ','D','RESET_B'))
        for dest,exp in re.findall(r'assign (\w+) = ([^;]*);',body):
            if exp in ("1'b0","1'b1"):
                ops.append((7+int(exp[-1]),dest,None,None))
            elif re.fullmatch(r'~?\w+',exp):
                ops.append((2 if exp.startswith('~') else 1,dest,exp.lstrip('~'),None))
            else:
                a,op,b = exp.split()
                ops.append(({'&':3,'|':4,'^':5}[op],dest,a,b))
        require(len(ops) == len(set(decl))-len(re.findall(r'\binput\s+',body)),name)
        models[name] = (set(pins),sorted(set(decl)-set(pins)),ops)
    require(sha256(json.dumps(signatures, sort_keys=True).encode()).hexdigest() == CELL_SET,
            "unrecognized IHP standard-cell definitions")
    return models


def run(net, lib, tech):
    require(sys.byteorder == "little", "the binary graph requires a little-endian host")
    for file, expected in SRAM_MODELS.items():
        require(digest(tech / file) == expected, "unsupported SRAM model " + file)
    for name in ("ops.dat", "config", "atlas", "facade.sv", "graph.json", "events.json", "events.saif"):
        require(not Path(name).exists() and not Path(name).is_symlink(),
                "use a fresh working directory, found " + name)
    models = model_data(lib.read_text())
    text = re.sub(r'/\*.*?\*/|//[^\n]*','',net.read_text(),flags=re.S)
    top = re.match(r'\s*module\s+(\w+)\s*\(([^;]+)\);',text)
    require(top,'expected one flat top')
    decl = re.compile(r'\s*(input|output|wire)\s+(?:\[(\d+):(\d+)\]\s+)?([^;]+);')
    name_ok = re.compile(r'[A-Za-z_]\w*')
    cursor = top.end()
    counter = 0
    global_pins = {}
    nets = {}
    bus = {}
    ios = {}
    def new():
        nonlocal counter
        counter += 1
        return counter
    while True:
        m = decl.match(text,cursor)
        if not m:
            break
        cursor = m.end()
        kind,left,right,names = m.groups()
        for name in map(str.strip,names.split(',')):
            require(not any(x.isspace() for x in name) and '=' not in name,name)
            ids = []
            bits = [name] if left is None else [f'{name}[{i}]' for i in range(int(right),int(left)+1)]
            require(bits,'unsupported vector')
            for bit in bits:
                if bit not in nets:
                    nets[bit] = new()
                ids.append(nets[bit])
                if name_ok.fullmatch(name):
                    global_pins[bit] = nets[bit]
            if left is not None:
                bus[name] = ids
            if kind in ('input','output'):
                require(name_ok.fullmatch(name) and name not in ios and (right in ('0',None)),name)
                ios[name] = kind, ids
    order = [x.strip() for x in top[2].split(',')]
    require(set(ios) == set(order) and len(order) == len(ios)
            and ios["clk"][0] == "input" and len(ios["clk"][1]) == 1, "top ports")
    inputs = [name for name in order if ios[name][0]=='input']
    outputs = [name for name in order if ios[name][0]=='output']
    wrapper = [f'module {top[1]}('+','.join(order)+');']
    for name in order:
        kind,ids = ios[name]
        vector = f'[{len(ids)-1}:0] ' if len(ids)>1 else ''
        wrapper.append(('output reg ' if kind=='output' else 'input wire ')+vector+name+';')
    wrapper += ['initial begin #0; forever begin', '  $largegate('+','.join(inputs+outputs)+');',
                '  @('+ ' or '.join(inputs) +'); #0;', 'end end','endmodule']
    Path('facade.sv').write_text('\n'.join(wrapper)+'\n')
    gates = open('ops.dat','wb')
    emit = struct.Struct('<IIII').pack
    for name,value in (("1'b0",0),("1'b1",1)):
        nets[name] = new()
        gates.write(emit(7+value,nets[name],0,0))
    macro = []
    atlas = []
    counts = {}
    def group(name,pins):
        data = [f'@{name}\n'] + [f'{sig} {wid}\n' for sig,wid in sorted(pins.items())]
        atlas.append((name,''.join(data)))
    group('',global_pins)
    instance = re.compile(r'\s*(\w+)\s+([a-zA-Z_][a-zA-Z0-9_$]*)\s*\((.*?)\)\s*;',re.S)
    conn = re.compile(r'\s*\.(\w+)\s*\(([^()]*)\)\s*,?')
    def unpack(name):
        if name in nets:
            return [nets[name]]
        if name in bus:
            return bus[name]
        sl = re.fullmatch(r'(\w+)\[(\d+):(\d+)\]',name)
        require(sl,name)
        return [nets[f'{sl[1]}[{k}]'] for k in range(int(sl[3]),int(sl[2])+1)]
    while True:
        m = instance.match(text,cursor)
        if not m:
            break
        typ,ident,connections = m.groups()
        counts[typ] = counts.get(typ,0)+1
        cursor = m.end()
        ci = 0
        wires = {}
        while True:
            p = conn.match(connections,ci)
            if not p:
                break
            ci = p.end()
            pin,expr = p[1],p[2].strip()
            require(pin not in wires,'duplicate pin')
            if expr.startswith('{') and expr.endswith('}'):
                wires[pin] = [i for w in reversed(expr[1:-1].split(',')) for i in unpack(w.strip())]
            elif expr in bus:
                wires[pin] = bus[expr]
            else:
                wires[pin] = unpack(expr) if expr else [new()]
        require(not connections[ci:].strip(),connections[ci:])
        if typ.startswith("RM_IHPSG13_1P_"):
            d,w = map(int,re.fullmatch(r'RM_IHPSG13_1P_(\d+)x(\d+)_c2_bm_bist',typ).groups())
            require((d,w) in ((64,64),(256,32),(512,64),(1024,64)),'macro shape')
            io = ['A_CLK','A_MEN','A_WEN','A_REN','A_DLY','A_BIST_EN','A_ADDR','A_DIN','A_BM','A_DOUT']
            args = io+['A_BIST_CLK','A_BIST_MEN','A_BIST_WEN','A_BIST_REN','A_BIST_ADDR','A_BIST_DIN','A_BIST_BM']
            require(set(wires)==set(args),typ)
            names = {}
            for pin,ids in wires.items():
                width = d.bit_length()-1 if pin.endswith('ADDR') else w if pin.endswith(('DIN','DOUT','BM')) else 1
                require(len(ids)==width,typ+' '+pin)
                for i,k in enumerate(ids):
                    names[pin if width==1 else f'{pin}[{i}]'] = k
            group(ident,names)
            macro.append([d,w,*chain.from_iterable(wires[pin] for pin in io)])
            continue
        require(typ in models and wires, "unsupported model " + typ)
        ports,internals,operations = models[typ]
        require(ports == wires.keys() and all(len(v)==1 for v in wires.values()),typ)
        sigs = {pin:v[0] for pin,v in wires.items()}
        sigs.update((k,new()) for k in internals)
        for op,q,a,b in operations:
            gates.write(emit(op,sigs[q],sigs[a] if a else 0,sigs[b] if b else 0))
        if typ.startswith("sg13g2_dfrbp"):
            gates.write(emit(9,sigs['CLK'],0,0))
        group(ident,sigs)
    require(text[cursor:].strip()=='endmodule',text[cursor:cursor+240])
    gates.close()
    with open('atlas','w') as f:
        last = None
        for name,data in sorted(atlas):
            require(last!=name,'duplicate instance')
            last = name
            f.write(data)
    require(counts, "missing gates")
    pin_count = sum(data.count('\n')-1 for _,data in atlas)
    with open('config','w') as f:
        print(counter,len(inputs),len(outputs),nets['clk'],len(macro),len(atlas)-1,pin_count,file=f)
        for name in inputs+outputs:
            print(len(ios[name][1]),*ios[name][1],file=f)
        for data in macro:
            print(*data,file=f)
    meta = dict(netlist_sha256=digest(net),cells_sha256=digest(lib),instances=sum(counts.values()),
                sram_instances=len(macro),sram_pins=sum(6+4+2*(d.bit_length()-1)+5*w for d,w,*_ in macro),
                cells=counts,nodes=counter,signals=pin_count,models_sha256=SRAM_MODELS,cell_set=CELL_SET,
                graph_sha256={name: digest(Path(name)) for name in ("config", "ops.dat", "atlas", "facade.sv")})
    Path('graph.json').write_text(json.dumps(meta,indent=2,sort_keys=True)+'\n')


if __name__ == '__main__':
    if len(sys.argv) != 4:
        sys.exit('usage: prepare.py NETLIST CELLS TECHDIR')
    run(*map(Path,sys.argv[1:]))
