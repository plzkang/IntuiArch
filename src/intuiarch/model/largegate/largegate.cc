// Four-state, single-clock, zero-delay event evaluator for flattened IHP graphs.
// The Icarus top-level testbench runs unmodified and owns every stimulus event.
#include <vpi_user.h>
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <iomanip>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>
using namespace std;
namespace {
using u8=uint8_t; using u32=uint32_t; using u64=uint64_t;
constexpr u8 X=3,Z=2;
using V=vector<u32>;
bool bad=false,started=false,sealed=false,profile=false;
void check(bool ok,const string& s) { if(!ok)throw runtime_error(s); }
void error(const char* s){bad=true;fprintf(stderr,"largegate: %s\n",s);vpip_set_return_value(1);vpi_control(vpiFinish,1);}
u64 ticks=0,start=0,stop=0,elapsed=0,prior=0,steps=0,evaluated=0;
u64 now(){s_vpi_time t{};t.type=vpiSimTime;vpi_get_time(nullptr,&t);return (u64(t.high)<<32)|t.low;}
u64 arg(string key){
    s_vpi_vlog_info a{};vpi_get_vlog_info(&a);
    for(int j=1;j<a.argc;j++) {
        string s=a.argv[j];
        if(!s.compare(0,key.size(),key)) {
            string t=s.substr(key.size());
            check(t.size()&&t.size()<=10&&t.find_first_not_of("0123456789")==string::npos,key);
            u64 v=stoull(t);
            check(v<=1000000000ull,"cycle range");
            return v;
        }
    }
    throw runtime_error("missing "+key);
}
struct Counter{u64 span[4]{},stamp=0,tc=0;u8 first=X;};
struct Gate{u32 kind=0,q=0,a=0,b=0;};
struct Edge{u32 idx=0,count=0;};
struct Port{vpiHandle h;V bits;vector<s_vpi_vecval> value;};
vector<Port> inputs,outputs;
vector<Counter> ctr;
vector<u8> state,enqueued;
vector<Gate> driver,flops;
vector<V> queue;
vector<Edge> fan;
V level,deps,alias;
u32 clk=0,top_level=0;
u64 nmem=0,npins=0,expected_instances=0,expected_pins=0;
bool ps=false;
chrono::steady_clock::time_point begin_time;
u8 inv(u8 a){return a<2 ? 1-a:X;}
u8 land(u8 a,u8 b){return !a||!b ? 0 : a==1&&b==1?1:X;}
u8 lor(u8 a,u8 b){return a==1||b==1 ? 1 : a==0&&b==0?0:X;}
u8 apply(u32 op,u8 a,u8 b){
    switch(op){
    case 1:return a;
    case 2:return inv(a);
    case 3:return land(a,b);
    case 4:return lor(a,b);
    case 5:return a<2&&b<2 ? a^b:X;
    case 7:return 0;
    case 8:return 1;
    default:throw runtime_error("bad opcode");
    }
}
inline void mark(u32 id){
    if(enqueued[id]) return;
    enqueued[id]=1;
    const auto d=level[id];queue[d].push_back(id);
    if(top_level<d)top_level=d;
}
inline void drive(u32 id,u8 v){
    if(state[id]==v)return;
    u8 old=state[id];
    if(elapsed){
        Counter& c=ctr[id];
        // A testbench may drive data from a DUT output at this same
        // timestamp (T02 cfg_addr). Icarus VCD retains only the last
        // value; charge exactly one transition from the pre-delta state.
        if(c.stamp==elapsed){
            c.tc-=c.first<2 && old<2 && c.first!=old;
        }else{
            c.span[old]+=elapsed-c.stamp;
            c.first=old;
            c.stamp=elapsed;
        }
        c.tc+=c.first<2 && v<2 && c.first!=v;
    }
    state[id]=v;
    Edge f=fan[id];
    for(u32 j=f.idx;j<f.idx+f.count;j++)mark(deps[j]);
}
inline void settle(){
    for(u32 i=1;i<=top_level;i++){
        auto& q=queue[i];
        evaluated+=q.size();
        for(u32 id:q){
            enqueued[id]=0;
            auto& g=driver[id];
            drive(id,apply(g.kind,state[g.a],state[g.b]));
        }
        q.clear();
    }
    top_level=0;
}
struct Memory{
    u32 d,w,clock,men,wen,ren,dly,bist;
    V addr,din,bm,dout;
    vector<u8> words;
    void sample(vector<pair<u32,u8>>& updates){
        if(state[dly]!=1||state[bist]!=0)throw runtime_error("unsupported SRAM DLY/BIST");
        if(state[men]!=1)return;
        bool wr=state[wen]==1,rd=state[ren]==1;
        if(!wr&&!rd)return;
        u32 loc=0; bool valid=true;
        for(int j=int(addr.size())-1;j>=0;j--){
            const u8 bit=state[addr[j]];
            if(bit>1)valid=false;
            loc=loc*2+(bit==1);
        }
        for(u32 i=0;i<w;i++){
            u8& data=words[loc*w+i];
            u8 v=valid?data:X;
            if(wr) {
                u8 mask=state[bm[i]];
                v=lor(land(v,inv(mask)),land(state[din[i]],mask));
                if(valid)data=v;
            }
            if(rd)updates.emplace_back(dout[i],v);
        }
    }
};
vector<Memory> memories;
vector<pair<u32,u8>> updates;
u32 depth(u32 q){
    if(level[q]) {check(level[q]!=UINT32_MAX,"combinational cycle");return level[q];}
    Gate g=driver[q];
    if(g.kind==0||g.kind==6)return 0;
    level[q]=UINT32_MAX;
    level[q]=1+max(depth(g.a),depth(g.b));
    return level[q];
}
u32 root(u32 id){while(driver[id].kind==1)id=driver[id].a;return id;}
void setup(){
    begin_time=chrono::steady_clock::now();
    profile=getenv("LARGEGATE_PROFILE")!=nullptr;
    int p=vpi_get(vpiTimePrecision,nullptr); check(p>=-12&&p<=-9,"time precision");
    ticks=1;while(p++ < -9)ticks*=10;
    start=(3+arg("+intuiarch_begin="))*10*ticks;stop=(3+arg("+intuiarch_end="))*10*ticks;
    check(start<stop && stop/ticks<10000000100ull,"window");
    ifstream in("config");u32 n,ni,no,nm;
    check(bool(in>>n>>ni>>no>>clk>>nm>>expected_instances>>expected_pins)
          && expected_instances && expected_pins && n<20000000&&ni&&no&&clk&&clk<=n,"bad config");
    ++n;
    state.assign(n,X);driver.resize(n);ctr.resize(n);level.assign(n,0);fan.resize(n);enqueued.resize(n);
    vector<bool> used(n);
    auto claim=[&](u32 q){check(q&&q<n&&!used[q],"multiple drivers");used[q]=true;};
    auto readv=[&](u32 w){V bits(w);for(u32& i:bits)check(bool(in>>i)&&i&&i<n,"bit");return bits;};
    auto it=vpi_iterate(vpiArgument,vpi_handle(vpiSysTfCall,nullptr));
    for(u32 i=0;i<ni+no;i++){
        u32 w;auto h=vpi_scan(it);check(h&&bool(in>>w)&&w==u32(vpi_get(vpiSize,h)),"width mismatch");
        V bits=readv(w);
        if(i<ni)for(auto k:bits)claim(k);
        (i<ni?inputs:outputs).push_back({h,bits,vector<s_vpi_vecval>((w+31)/32)});
    }
    check(!vpi_scan(it),"port count");
    V clocks;
    for(u32 j=0;j<nm;j++){
        auto& m=memories.emplace_back();
        check(bool(in>>m.d>>m.w>>m.clock>>m.men>>m.wen>>m.ren>>m.dly>>m.bist),"memory");
        for(auto id:{m.clock,m.men,m.wen,m.ren,m.dly,m.bist})
            check(id&&id<n,"memory pin");
        check(m.d>0&&m.w>0,"memory dimension");
        int aw=__builtin_ctz(m.d);
        check(m.d<=1024&&m.w<=64&&m.d==(1u<<aw),"memory shape");
        m.addr=readv(aw);m.din=readv(m.w);m.bm=readv(m.w);m.dout=readv(m.w);
        clocks.push_back(m.clock);
        for(auto id:m.dout)claim(id);
        m.words.assign(m.d*m.w,X);nmem++;npins+=10+2*aw+5*m.w;
    }
    in>>ws;
    check(in.eof(),"trailing graph data");
    ifstream ops("ops.dat",ios::binary);Gate g;
    static_assert(sizeof(Gate)==16,"unsupported graph layout");
    while(ops.read(reinterpret_cast<char*>(&g),sizeof(g))){
        check(g.kind&&g.kind<=9&&g.q&&g.q<n&&g.a<n&&g.b<n,"gate range");
        if(g.kind==9){clocks.push_back(g.q);continue;}
        claim(g.q);driver[g.q]=g;
        if(g.kind==6){flops.push_back(g);continue;}
        if(g.a)fan[g.a].count++;
        if(g.b)fan[g.b].count++;
    }
    check(ops.eof()&&!ops.gcount(),"gate file");
    u32 total=0,maxd=0;
    for(u32 i=1;i<n;i++){
        if(!used[i]&&fan[i].count)throw runtime_error("undriven internal net "+to_string(i));
        if(!used[i])state[i]=Z;
        maxd=max(maxd,depth(i));
    }
    for(auto c:clocks)check(root(c)==clk,"gated, inverted or non-primary clock");
    for(auto f:flops)check(driver[root(f.b)].kind==8,"non-constant asynchronous reset");
    for(auto& m:memories){
        check(driver[root(m.dly)].kind==8&&driver[root(m.bist)].kind==7,"non-constant DLY/BIST");
        for(auto id:{m.men,m.wen,m.ren})check(root(id)!=clk,"clock as SRAM data");
        for(auto ptr:{&m.addr,&m.din,&m.bm})
            for(auto id:*ptr)check(root(id)!=clk,"clock as SRAM data");
    }
    for(auto& g:driver)if(g.kind>1)
        check(root(g.a)!=clk&&root(g.b)!=clk,"clock as data");
    // At zero delay a continuous wire assignment is an exact four-state
    // alias. Keep every original port and pin in the atlas, but schedule
    // and count its source once. No Boolean optimization crosses a gate.
    alias.resize(n);
    for(u32 i=1;i<n;i++)alias[i]=root(i);
    for(auto& port:outputs)for(auto& i:port.bits)i=alias[i];
    for(auto& m:memories){
        m.men=alias[m.men];m.wen=alias[m.wen];m.ren=alias[m.ren];
        m.dly=alias[m.dly];m.bist=alias[m.bist];
        for(auto ptr:{&m.addr,&m.din,&m.bm})
            for(auto& i:*ptr)i=alias[i];
    }
    for(auto& f:flops)f.a=alias[f.a];
    fan.assign(n,{});
    for(auto& x:driver)if(x.kind>1&&x.kind!=6){
        x.a=alias[x.a];x.b=alias[x.b];
        if(x.a)fan[x.a].count++;
        if(x.b)fan[x.b].count++;
    }
    for(auto& f:fan){
        f.idx=total;total+=f.count;f.count=0;
    }
    deps.resize(total);queue.resize(maxd+1);
    for(auto x:driver)if(x.kind>1&&x.kind!=6){
        for(auto a:{x.a,x.b})if(a){auto& f=fan[a];deps[f.idx+f.count++]=x.q;}
        mark(x.q);
    }
    started=true;
    if(profile)fprintf(stderr,"largegate initialized: %u nets, %u levels, %zu FF, %zu memories\n",
            n-1,maxd,flops.size(),memories.size());
}
// Once the window is closed the original bench still runs all guard cycles.
void seal(){
    if(sealed)return;
    sealed=true;
    for(u32 i=1;i<ctr.size();i++){
        auto& c=ctr[i];c.span[state[i]]+=stop-start-c.stamp;
    }
}
u64 next_edge=0;
PLI_INT32 step(PLI_BYTE8*){
    try{
        if(!started)setup();
        u64 stamp=now();
        if(!steps&&stamp)throw runtime_error("missing initial sample");
        if(steps&&stamp<prior)throw runtime_error("time reversed");
        if(stamp>stop)seal();
        prior=stamp; steps++;
        elapsed=stamp<start?0:min(stamp,stop)-start;
        if(stamp>stop)elapsed=0; // post-window values must not replace the terminal state
        if((elapsed*2)%ticks)ps=true;
        u8 old=state[clk];
        bool changed=false;
        for(auto& port:inputs){
            s_vpi_value v{};v.format=vpiVectorVal;vpi_get_value(port.h,&v);
            for(size_t j=0;j<port.bits.size();j++){
                auto w=v.value.vector[j>>5];u32 mask=1u<<(j&31);
                u8 b=!!(w.aval&mask)+2*!!(w.bval&mask);
                auto id=port.bits[j];if(id!=clk&&state[id]!=b)changed=true;
                drive(id,b);
            }
        }
        if(state[clk]>1)throw runtime_error("unknown primary clock");
        if(old!=state[clk]){
            if(stamp!=next_edge||(!stamp&&state[clk]))throw runtime_error("wrong clock phase or period");
            next_edge+=5*ticks;
        }
        if(!old&&state[clk]){
            if(changed)throw runtime_error("input changed on rising edge");
            updates.clear();
            for(auto& f:flops)if(state[f.q]!=state[f.a])updates.emplace_back(f.q,state[f.a]);
            for(auto& m:memories)m.sample(updates);
            for(auto u:updates)drive(u.first,u.second);
        }
        settle();
        for(auto& port:outputs){
            for(auto& x:port.value)x={};
            for(size_t j=0;j<port.bits.size();j++){
                auto& w=port.value[j>>5];u32 mask=1u<<(j&31);
                u8 b=state[port.bits[j]];
                if(b&1)w.aval|=mask;
                if(b&2)w.bval|=mask;
            }
            s_vpi_value v{};v.format=vpiVectorVal;v.value.vector=port.value.data();
            vpi_put_value(port.h,&v,nullptr,vpiNoDelay);
        }
    } catch(const exception& e){error(e.what());}
    return 0;
}
PLI_INT32 done(p_cb_data){
    if(bad)return 0;
    if(!started){fprintf(stderr,"largegate: no DUT samples\n");vpip_set_return_value(1);return 0;}
    try{
        seal();
        auto end_time=chrono::steady_clock::now();
        u64 n=(stop-start)/(ticks*10),unit=ps?1000:1;
        check(now()>=stop && ctr[clk].tc==2*n && ctr[clk].span[1]==n*5*ticks,"incomplete clock");
        ifstream atlas("atlas");
        ofstream out("events.saif");
        out<<"(SAIFILE (SAIFVERSION \"2.0\") (DIRECTION \"backward\") (DIVIDER /)\n"
             <<"(TIMESCALE 1 "<<(ps?"ps":"ns")<<") (DURATION "<<20*n*unit<<") (INSTANCE dut\n";
        u64 unknown=0,total=0,instances=0;
        string name;u32 id;
        check(bool(atlas>>name)&&name=="@","missing top");out<<"(NET\n";
        while(atlas>>name){
            if(name[0]=='@'){
                out<<(instances?"))\n":")\n")<<"(INSTANCE "<<name.substr(1)<<"\n(NET\n";instances++;
                continue;
            }
            check(bool(atlas>>id)&&id<ctr.size(),"invalid alias");
            auto& c=ctr[alias[id]];
            auto t=[&](int i){return c.span[i]*2*unit/ticks;};
            check(t(0)+t(1)+t(2)+t(3)==20*n*unit,"duration mismatch");
            out<<"("<<name<<" (T0 "<<t(0)<<") (T1 "<<t(1)<<") (TX "<<t(X)<<") (TZ "<<t(Z)
               <<") (TC "<<c.tc<<"))\n";
            unknown+=t(X)+t(Z);total+=20*n;
        }
        check(atlas.eof()&&instances==expected_instances&&total==expected_pins*20*n,"incomplete pin atlas");
        out<<"))\n))\n";out.close();check(bool(out),"saif write");
        ofstream meta("events.json");
        meta<<"{\"duration_ns\":"<<n*20<<",\"clock_toggles\":"<<2*n<<",\"instances\":"<<instances
            <<",\"sram_instances\":"<<nmem<<",\"sram_pins\":"<<npins<<",\"unknown_pin_ns\":";
        if(unknown%unit==0)meta<<unknown/unit;
        else meta<<fixed<<setprecision(3)<<double(unknown)/unit;
        meta<<",\"recorded_pin_ns\":"<<total<<"}\n";
        meta.close();check(bool(meta),"metadata write");
        if(profile)fprintf(stderr,"largegate %.4fs main, %.4fs SAIF, %llu evaluations, %llu steps\n",
                chrono::duration<double>(end_time-begin_time).count(),
                chrono::duration<double>(chrono::steady_clock::now()-end_time).count(),
                (unsigned long long)evaluated,(unsigned long long)steps);
    }catch(const exception&e){
        fprintf(stderr,"largegate: %s\n",e.what());
        vpip_set_return_value(1);
    }
    return 0;
}
void reg(){
    s_vpi_systf_data fn{};fn.type=vpiSysTask;fn.tfname=const_cast<char*>("$largegate");fn.calltf=step;
    vpi_register_systf(&fn);
    s_cb_data cb{};cb.reason=cbEndOfSimulation;cb.cb_rtn=done;vpi_register_cb(&cb);
}
}
extern "C"{void (*vlog_startup_routines[])()={reg,nullptr};}
