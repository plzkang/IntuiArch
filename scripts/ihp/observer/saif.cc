// Read-only Icarus VPI observer for IntuiArch flat IHP gate simulations.
// Uses the same 4-state event engine, timing and drivers as the VCD run.
// cbValueChange queues each alias once; only read settled end-of-slot values.
#include <vpi_user.h>
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fstream>
#include <iomanip>
#include <map>
#include <set>
#include <string>
#include <vector>
#include <stdexcept>
namespace {
using namespace std;
using u64=uint64_t;
struct Bit {
    u64 residence[4]={0,0,0,0},last=0,count=0;
    int state=3; // little-endian aval + 2*bval = 0, 1, Z, X
    void set(u64 t,int next){
        if(next==state) return;
        residence[state]+=t-last;
        count+=t && state<2 && next<2;
        state=next; last=t;
    }
    void finish(u64 end){residence[state]+=end-last;}
};
struct Signal {
    vpiHandle obj;
    vector<Bit> bits;
    bool queued=false;
    Signal(vpiHandle h,unsigned n):obj(h),bits(n){}
};
deque<Signal> signals;
vector<Signal*> dirty;
map<int,Signal*> aliases;
map<string,map<string,Bit*>> groups;
set<string> macros;
Bit *clk=nullptr;
u64 start=0,stop=0,ticks=0,half=0,cycles=0,unit=1;
bool failed=false,initialized=false;
void require(bool ok,const string& message){ if(!ok) throw runtime_error(message); }
void error(const char *why){
    if(!failed) fprintf(stderr,"SAIF error: %s\n",why);
    failed=true;
    vpip_set_return_value(1);
}
u64 now(){
    s_vpi_time stamp{}; stamp.type=vpiSimTime;
    vpi_get_time(nullptr,&stamp);
    return (u64(stamp.high)<<32)|stamp.low;
}
void hook(int reason, PLI_INT32(*fn)(p_cb_data),vpiHandle obj=nullptr,Signal* sig=nullptr){
    s_vpi_time t{}; t.type=reason==cbReadOnlySynch ? vpiSimTime : vpiSuppressTime;
    s_vpi_value v{}; v.format=vpiSuppressVal;
    s_cb_data cb{}; cb.reason=reason; cb.cb_rtn=fn; cb.obj=obj;
    cb.time=&t; cb.value=&v; cb.user_data=reinterpret_cast<PLI_BYTE8*>(sig);
    vpiHandle h=vpi_register_cb(&cb);
    require(h,"callback registration failed");
    vpi_free_object(h);
}
PLI_INT32 settled(p_cb_data){
    if(failed) return 0;
    const u64 stamp=now();
    if(stamp>stop) return 0;
    const u64 t=stamp>start ? stamp-start : 0;
    if((t*2)%ticks) unit=1000;
    s_vpi_value value{}; value.format=vpiVectorVal;
    for(auto* s:dirty){
        s->queued=false;
        vpi_get_value(s->obj,&value);
        auto* words=value.value.vector;
        for(size_t i=0;i<s->bits.size();++i){
            Bit& b=s->bits[i];
            unsigned mask=1u<<(i&31);
            auto w=words[i>>5];
            int state=!!(w.aval&mask)+2*!!(w.bval&mask);
            if(&b==clk && t && state!=b.state &&
               (t!=(b.count+1)*half || state!=int(1-b.count%2))){
                error("bad clock phase or period");
                return 0;
            }
            b.set(t,state);
        }
    }
    dirty.clear();
    return 0;
}
PLI_INT32 change(p_cb_data cb){
    Signal* s=reinterpret_cast<Signal*>(cb->user_data);
    if(!s->queued && !failed){
        if(dirty.empty()){
            try { hook(cbReadOnlySynch,settled); }
            catch(exception const& e){error(e.what()); return 0;}
        }
        s->queued=true;
        dirty.push_back(s);
    }
    return 0;
}
bool id(const string& n,bool inst){
    if(n.empty() || (!isalpha((unsigned char)n[0]) && n[0]!='_')) return false;
    for(unsigned char c:n) if(!isalnum(c) && c!='_' && !(inst && c=='$')) return false;
    return true;
}
int bound(vpiHandle net,int kind){
    s_vpi_value v{}; v.format=vpiIntVal;
    vpiHandle h=vpi_handle(kind,net); require(h,"missing vector range");
    vpi_get_value(h,&v);
    return v.value.integer;
}
const set<string> macro_pins={"A_CLK","A_MEN","A_WEN","A_REN","A_ADDR","A_DIN","A_DLY","A_DOUT","A_BM",
    "A_BIST_CLK","A_BIST_EN","A_BIST_MEN","A_BIST_WEN","A_BIST_REN",
    "A_BIST_ADDR","A_BIST_DIN","A_BIST_BM"};
const map<string,pair<int,int>> geometry={
    {"RM_IHPSG13_1P_64x64_c2_bm_bist",{6,64}},
    {"RM_IHPSG13_1P_256x32_c2_bm_bist",{8,32}},
    {"RM_IHPSG13_1P_512x64_c2_bm_bist",{9,64}},
    {"RM_IHPSG13_1P_1024x64_c2_bm_bist",{10,64}}
};
void collect(vpiHandle mod,const string& name){
    const bool cell=!name.empty();
    const string def=vpi_get_str(vpiDefName,mod);
    const bool macro=geometry.count(def);
    require(!cell || id(name,true),"invalid instance "+name);
    require(!cell || macro || def.rfind("sg13g2_",0)==0,"unknown leaf "+def);
    if(macro) macros.insert(name);
    if(cell && !macro) require(!vpi_iterate(vpiModule,mod),"unexpected hierarchy in "+name);
    auto& group=groups[name];
    map<string,int> widths;
    for(int type:{vpiNet,vpiReg,vpiIntegerVar}){
        auto it=vpi_iterate(type,mod);
        if(!it) continue;
        while(auto h=vpi_scan(it)){
            string n=vpi_get_str(vpiName,h);
            if(!id(n,false)){
                require(!cell,"unsupported cell pin "+n);
                continue;
            }
            if(cell && (n.rfind("int_fwire",0)==0 || n.rfind("delayed_",0)==0 ||
                        n.rfind("notifier",0)==0)) continue;
            if(macro && !macro_pins.count(n)) continue;
            int width=vpi_get(vpiSize,h);
            require(width>0 && width<=65536,"bad width");
            widths[n]=width;
            int key=type==vpiNet ? vpi_get(_vpiNexusId,h) : 0;
            Signal* alias=key ? aliases[key] : nullptr;
            if(!alias){
                signals.emplace_back(h,width); alias=&signals.back();
                if(key) aliases[key]=alias;
            }
            require(alias->bits.size()==size_t(width),"alias width mismatch");
            int left=width>1 ? bound(h,vpiLeftRange) : 0;
            int right=width>1 ? bound(h,vpiRightRange) : 0;
            require(abs(left-right)+1==width,"bad index bounds");
            for(int i=0;i<width;i++){
                string pin=n;
                if(width>1) pin+="["+to_string(right+(left<right?-i:i))+"]";
                Bit* b=&alias->bits[i];
                auto old=group.emplace(pin,b);
                require(old.first->second==b,"conflicting alias for "+name+"/"+pin);
            }
        }
    }
    require(!group.empty(),"no pins on "+name);
    if(macro){
        auto [addr,data]=geometry.at(def);
        for(const auto& n:macro_pins){
            int w=n.find("ADDR")!=string::npos ? addr :
                  n.find("DIN")!=string::npos || n.find("DOUT")!=string::npos || n.find("_BM")!=string::npos ? data : 1;
            require(widths[n]==w,"missing or malformed SRAM pin "+name+"/"+n);
        }
    }
}
u64 arg(const string& prefix){
    s_vpi_vlog_info info{}; require(vpi_get_vlog_info(&info),"no arguments");
    for(int j=1;j<info.argc;j++){
        string s=info.argv[j];
        if(s.rfind(prefix,0)==0){
            string tail=s.substr(prefix.size()); size_t len=0;
            u64 n=stoull(tail,&len);
            require(len==tail.size() && n<=1000000000,"invalid activity cycle");
            return n;
        }
    }
    throw runtime_error("missing "+prefix);
}
PLI_INT32 finish(p_cb_data){
    if(failed || !initialized) return 0;
    try {
        require(now()>=stop,"short activity window");
        for(auto& s:signals) for(auto& b:s.bits) b.finish(stop-start);
        require(clk && clk->count==2*cycles && clk->residence[1]==cycles*half,"incomplete clock");
        u64 unknown=0,total=0,macro_width=0;
        ofstream out("vpi.saif");
        out<<"(SAIFILE (SAIFVERSION \"2.0\") (DIRECTION \"backward\") (DIVIDER /)\n"
           <<"(TIMESCALE 1 "<<(unit==1?"ns":"ps")<<") (DURATION "<<cycles*20*unit<<") (INSTANCE dut\n";
        for(auto const& [inst,pins]:groups){
            if(!inst.empty()) out<<"(INSTANCE "<<inst<<"\n";
            if(macros.count(inst)) macro_width+=pins.size();
            out<<"(NET\n";
            for(auto const& [pin,bit]:pins){
                const auto* r=bit->residence;
                auto t=[&](int b){return r[b]*2*unit/ticks;};
                require(t(0)+t(1)+t(2)+t(3)==20*cycles*unit,"residence sum");
                out<<"("<<pin<<" (T0 "<<t(0)<<") (T1 "<<t(1)<<") (TX "<<t(3)<<") (TZ "<<t(2)
                   <<") (TC "<<bit->count<<"))\n";
                unknown+=t(2)+t(3);
                total+=20*cycles;
            }
            out<<(inst.empty()?")\n":"))\n");
        }
        out<<"))\n";
        out.close(); require(bool(out),"SAIF write failure");
        ofstream meta("vpi.json");
        meta<<"{\"duration_ns\":"<<20*cycles<<",\"clock_toggles\":"<<clk->count
            <<",\"instances\":"<<groups.size()-1<<",\"sram_instances\":"<<macros.size()
            <<",\"sram_pins\":"<<macro_width<<",\"unknown_pin_ns\":";
        if(unknown%unit==0) meta<<unknown/unit;
        else meta<<fixed<<setprecision(3)<<double(unknown)/unit;
        meta<<",\"recorded_pin_ns\":"<<total<<"}\n";
        meta.close(); require(bool(meta),"metadata write failure");
    } catch(exception const& e){error(e.what());}
    return 0;
}
PLI_INT32 start_sim(p_cb_data){
    try {
        int precision=vpi_get(vpiTimePrecision,nullptr);
        require(precision<=-9 && precision>=-12,"unsupported simulation precision");
        ticks=1; for(int p=-9;p>precision;p--) ticks*=10;
        u64 a=arg("+intuiarch_begin="),b=arg("+intuiarch_end=");
        require(a<b,"empty activity window");
        start=(3+a)*10*ticks; stop=(3+b)*10*ticks; half=5*ticks; cycles=b-a;
        auto dut=vpi_handle_by_name(const_cast<char*>("tb.dut"),nullptr);
        require(dut,"missing tb.dut");
        collect(dut,"");
        auto it=vpi_iterate(vpiModule,dut);
        require(it,"missing gate instances");
        while(auto sub=vpi_scan(it)){
            string name=vpi_get_str(vpiName,sub); collect(sub,name);
        }
        clk=groups.at("").at("clk");
        dirty.reserve(signals.size());
        for(auto& s:signals){
            s.queued=true; dirty.push_back(&s);
            hook(cbValueChange,change,s.obj,&s);
        }
        hook(cbReadOnlySynch,settled);
        hook(cbEndOfSimulation,finish);
        initialized=true;
    }catch(exception const& e){error(e.what());}
    return 0;
}
void register_observer(){ hook(cbStartOfSimulation,start_sim); }
}
extern "C" {
void (*vlog_startup_routines[])()={register_observer,nullptr};
}
