/* Host-only replay of the public PMIC GLINK message codec; no device I/O. */
#include "ShengBattmgr.h"
#include <assert.h>
#include <string.h>

static uint32_t word(const uint8_t *p) {uint32_t v; memcpy(&v,p,4); return v;}
static int reply(ShengBattmgr *b,unsigned op,unsigned id,unsigned value) {
    const uint32_t r[]={32778,1,op,id,value,0};
    return sheng_battmgr_receive(b,(const uint8_t *)r,sizeof(r));
}
static void exercise(int port,unsigned budget,unsigned online,int stale,unsigned family) {
    ShengBattmgr b; sheng_battmgr_init(&b); b.sdp_limit_ua=budget;
    b.xm_due=1; sheng_battmgr_refresh(&b,1); uint8_t q[24];
    assert(sheng_battmgr_next(&b,q)==24 && word(q+8)==0x50 && word(q+16)==86);
    assert(!sheng_battmgr_next(&b,q) && reply(&b,0x50,85,1)==BmIgnored);
    assert(reply(&b,0x50,86,300)==BmAnswer);
    do {
        assert(sheng_battmgr_next(&b,q)==24); unsigned op=word(q+8), id=word(q+16), v=0;
        if(op==0x30){assert(id!=12 && id!=20 && id!=21);
            switch(id){case 13:v=2560;break;case 15:v=7711;break;case 16:v=261;break;
            case 17:v=8600000;break;case 18:v=7836000;break;case 4:v=10000;break;}}
        else {assert(op==0x32); if(id==0)v=online; if(id==7)v=port;
            if(id==1)v=5100000; if(id==5)v=100000;
            if(id==7 && stale){sheng_battmgr_timeout(&b);continue;}}
        assert(reply(&b,op,id,v)!=BmIgnored);
    } while(!b.cycles_done);
    ShengBatterySnapshot s;sheng_battmgr_snapshot(&b,&s);
    assert(s.percent==100 && s.temperature==2560 && s.temperature_valid && s.raw_mah==7711);
    assert(s.cycles==261 && s.design_mah==8600 && s.full_mah==7836 && s.time_to_full_min==-1);
    assert(s.adapter_family==family);
    if(port==1 && online && budget==500000 && !stale){assert(sheng_battmgr_next(&b,q)==24);
        assert(word(q+8)==0x33 && word(q+16)==5 && word(q+20)==500000);
        assert(reply(&b,0x33,4,0)==BmIgnored && reply(&b,0x33,5,0)==BmAnswer);
    } else assert(!sheng_battmgr_next(&b,q));
}
int main(void){exercise(1,500000,1,0,0xe0004000); exercise(1,0,1,0,0xe0004000);
    exercise(1,500000,0,0,0xe0004000);exercise(1,500000,1,1,0xe0004007);
    for(int i=0x80;i<=0x84;i++)exercise(i,500000,1,0,i==0x83?0xe0004007:0xe0004004);
    exercise(6,500000,1,0,0xe000400a);
}
