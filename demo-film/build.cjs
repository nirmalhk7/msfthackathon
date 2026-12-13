const fs=require('fs')
const rows=[
['flagship','SPACE RACE    /    01','BnL Corp.','Nine specialist desks run one space company.','Their biggest earner? Power beamed from orbit.'],
['network','INFRASTRUCTURE    /    02','Ground &<br>telecom','Ground rents out our launch pad and tracking dish.','Telecom matches bandwidth requests to satellite passes.'],
['power','SATELLITES    /    03','Power from<br>orbit','Our satellites beam power to buyers. We also price orbital computing time.','We test collision avoidance and offer software licenses.'],
['supply','SUPPLY CHAIN    /    04','Mining &<br>freight','Mining compares ore yields against extraction costs.','Freight checks whether cargo can reach the buyer on time.'],
['metals','MATERIALS    /    05','Refinery &<br>rare earths','The refinery prices processing and delivery.','Our rare earths desk checks resale prices against fees.'],
['factory','MANUFACTURING    /    06','Chips &<br>pharma','Our semiconductors desk estimates chip production and shipping costs.','Pharma checks how much protein survives the trip home.'],
['glass','FIBER STUDY    /    07','Glass in<br>zero gravity','Can we sell ZBLAN optical fiber made in orbit?','Our model checks production costs and looks for buyers before we commit.'],
['agents','TECHNOLOGY PARTNERS    /    08','The swarm','We used Anthropic’s Claude Code to build Python agents. Microsoft Azure hosted them.','Durable Intelligence’s Swarm API coordinated the agents.'],
['run','DURABLE INTELLIGENCE    /    09','Revenue by tick','We read Space Race telemetry via WebSocket and market prices via REST.','SQLite tracked our revenue from tick 4,810 to 6,183.'],
['result','BNL CORP.    /    TICK 6,183',' $1,666,066','Simulated revenue','Beamed power earned $1,612,553. Ground utilities added $53,513.']
]
const rep=(n,f)=>Array.from({length:n},(_,i)=>f(i)).join('')
const mint='#76e7ea',hot='#ff713e',ink='#071320',white='#f6f2df'
const ring=(r,c=mint)=>`<circle r="${r}" stroke="${c}"/>`
const group=(tr,x)=>`<g transform="${tr}">${x}</g>`
const globe=group('rotate(22)',`<circle r="260" fill="url(#sea)"/>`+rep(13,i=>`<ellipse rx="${20*i}" ry="260" opacity=".52"/>`)+rep(17,i=>{let y=(i-8)*30,x=Math.sqrt(260**2-y*y);return `<path d="M${-x} ${y}H${x}" opacity=".5"/>`}))
const panels=rep(2,i=>group('scale('+(i?-1:1)+' 1)',`<rect x="60" y="-76" width="252" height="152" fill="#183b60" stroke="${white}"/>`+rep(12,j=>`<path d="M${60+21*j} -76v152"/>`)+rep(5,j=>`<path d="M60 ${j*25-50}h252"/>`)))
const sat=panels+`<rect x="-63" y="-96" width="126" height="192" rx="9" fill="${hot}" stroke="${white}"/><path d="M-63 -63h126M-63 64h126" stroke="${ink}" stroke-width="9"/><circle r="43" fill="${ink}"/>`+ring(30)+ring(24)
const block=`<path d="M-134 0L0 -72 134 0V66L0 138 -134 66Z" fill="#193a53"/><path d="M-134 0L0 72 134 0 0 -72Z" fill="${mint}"/><path d="M0 72V138" stroke="${white}"/>`
const art=[
globe+group('rotate(-31)',`<ellipse rx="391" ry="122" stroke="${white}" stroke-width="3"/>`+group('translate(305 -76) scale(.34)',sat)),
group('rotate(-32)',`<path d="M-230 0Q0 350 230 0Z" fill="url(#sea)" stroke-width="5"/><path d="M-230 0L0 -93 230 0M0 -93V172" stroke="${white}" stroke-width="5"/><circle cy="-93" r="19" fill="${hot}"/>`+rep(4,i=>`<path d="M-${40+i*35} -${144+i*31}q${40+i*35} -${43+i*27} ${80+i*70} 0" stroke="${hot}" stroke-width="7"/>`))+`<path d="M66 133L-31 266H215L97 129M-70 267H251" stroke-width="9"/>`,
group('rotate(-18)',`<path d="M-43 0L-150 288H150L43 0" fill="url(#beam)" stroke="none"/>`+sat),
group('translate(0 61)',group('translate(-137 0)',block)+group('translate(137 0)',block)+group('translate(0 75)',block)+group('translate(0 -111)',block))+`<path d="M-131 -51L0 -271 131 -51" stroke="${hot}" stroke-width="6"/>`,
rep(6,i=>group('rotate('+60*i+')',`<path d="M0 -296L99 -138 0 0 -99 -138Z" fill="${i%2?'#194d68':'#112d45'}"/><path d="M0 -296V0L-99 -138Z" fill="${i%2?mint:hot}" opacity=".75"/>`)),
group('rotate(-12)',`<circle r="269" fill="url(#sea)"/>`+rep(13,i=>{let y=(i-6)*40,x=Math.sqrt(269**2-y*y);return `<path d="M${-x} ${y}h${2*x}M${y} ${-x}v${2*x}" stroke-width="5" stroke="${ink}"/>`})+rep(6,i=>`<rect x="${i*40-120}" y="${i*40-120}" width="36" height="36" fill="${hot}"/>`)),
rep(45,i=>`<path d="M-310 ${-246+i*6}C-60 ${-300+i*13} -80 ${340-i*12} 310 ${260-i*7}" stroke="${i%4?mint:hot}" stroke-width="3"/>`),
rep(9,i=>group('rotate('+40*i+')',`<path d="M0 0V-246L158 -189Z"/><circle cy="-246" r="31" fill="${ink}" stroke-width="4"/><circle cy="-246" r="14" fill="${mint}"/>`))+`<circle r="87" fill="${hot}"/>`+ring(64,ink),
rep(6,i=>`<path d="M-300 ${180-i*78}h600" opacity=".4"/>`)+`<polyline class="plot" stroke="${hot}" stroke-width="9" points="${[62043,62547,62811,63300,63889,64892,65820,66324,75199,83420,84531,85205,85255,85294,85294,85399,103750,164086,266435,392416,520507,644008,804484,990931,1168355,1206096,1365531,1522795,1666066].map((v,i)=>[i*600/28-300,180-390*v/1666066].join(',')).join(' ')}"/><g stroke="none" fill="${white}" font-family="Mono" font-size="30"><text x="-300" y="236">4,810</text><text x="206" y="236">6,183</text><text x="-300" y="-240">$1.67M</text><text x="-300" y="135">$62K</text></g>`,
globe+ring(294,hot)]
let hosts=''
rows.forEach(([id,label,title,line1,line2],i)=>{
hosts+=`<div id="${id}" class="clip" data-composition-id="${id}" data-composition-src="compositions/${id}.html" data-start="${6*i}" data-duration="6" data-track-index="1" data-track-kind="graphics" data-width="1920" data-height="1080"></div>\n`
let svg=`<svg width="810" height="810" viewBox="-425 -425 850 850" fill="none" stroke="${mint}" stroke-width="1.6"><defs><linearGradient id="sea" x2=".9" y2=".3"><stop stop-color="#86fbf8"/><stop offset=".44" stop-color="#176b9a"/><stop offset="1" stop-color="#05101f"/></linearGradient><linearGradient id="beam" x2="0" y2="1"><stop stop-color="${hot}"/><stop offset="1" stop-color="${hot}" stop-opacity="0"/></linearGradient></defs><g class="orbit">${ring(356)}${rep(120,j=>group('rotate('+3*j+')',`<path d="M0 -366v${j%5?6:17}" stroke-width="3"/>`))}<circle cy="-356" r="13" fill="${hot}" stroke="none"/></g><g class="model">${art[i]}</g></svg>`
fs.writeFileSync('compositions/'+id+'.html',`<template>
<div id="root" data-composition-id="${id}" data-width="1920" data-height="1080">
<style>
#root{position:absolute;inset:0;background:radial-gradient(ellipse at 75% 44%,#102b43,#06111f 64%);color:${white};font-family:Title;overflow:hidden}
${i===8?'#root .orbit{opacity:0}':''}
#root .art{position:absolute;left:${i===9?1070:1005}px;top:130px}
#root .copy{position:absolute;left:192px;top:190px;width:790px}
#root .label,#root .foot{font:29px Mono;letter-spacing:3px;color:${mint}}
#root h1{margin:49px 0 35px;font-size:${i===9?166:i===0?149:i===8?91:100}px;line-height:1;letter-spacing:-.055em;white-space:nowrap}
#root p{font-size:${i===7?39:42}px;letter-spacing:-.023em;line-height:1.16;margin:0 0 26px}
#root .second{color:#b6d2e5}
#root .foot{position:absolute;left:192px;bottom:119px;width:1536px;padding-top:21px;border-top:2px solid #405266;color:${white}}
#root .bar{height:5px;background:${hot};position:absolute;top:-3px;width:100%}
#root .num{float:right;color:${hot}}
</style>
<div class="art">${svg}</div><div class="copy"><div class="label">${label}</div><h1>${title}</h1><p>${line1}</p><p class="second">${line2}</p></div>
<div class="foot"><div class="bar"></div>BNL CORP. &nbsp; / &nbsp; SPACE RACE <span class="num">${String(i+1).padStart(2,'0')} &nbsp; / &nbsp; 10</span></div>
</div>
<script>
window.__timelines=window.__timelines||{};
{
const tl=gsap.timeline({paused:true});
tl.from('.art',{scale:.84,opacity:.4,duration:.68,ease:'power3.out'},0)
.to('.orbit',{rotation:116,transformOrigin:'50% 50%',duration:6,ease:'none'},0)
.fromTo('.model',{y:12},{y:-12,rotation:${[10,0,6,0,18,8,0,20,0,14][i]},transformOrigin:'50% 50%',duration:6,ease:'sine.inOut'},0)
.from('h1',{x:-48,duration:.56,ease:'power3.out'},0)
.from('p',{y:18,opacity:0,duration:.35,stagger:.28},.12)
.fromTo('.bar',{scaleX:${i/10},transformOrigin:'left center'},{scaleX:${(i+1)/10},duration:6,ease:'none'},0)
.to('.copy',{opacity:0,x:26,duration:.18},5.82);
${i===8?"tl.fromTo('.plot',{strokeDasharray:1200,strokeDashoffset:1200},{strokeDashoffset:0,duration:4.3,ease:'power1.out'},0);":''}
window.__timelines['${id}']=tl;
}
</script></template>`)
})
fs.writeFileSync('index.html',`<!doctype html><html><head><style>@font-face{font-family:Title;src:url('assets/title.woff2')}@font-face{font-family:Mono;src:url('assets/mono.woff2')}body{margin:0;background:#06111f}</style><script src="assets/gsap.min.js"></script></head><body><div id="root" data-composition-id="main" data-start="0" data-duration="60" data-width="1920" data-height="1080">
${hosts}<audio class="clip" id="music" data-start="0" data-duration="60" data-track-index="2" src="assets/score.wav"></audio></div><script>window.__timelines=window.__timelines||{};window.__timelines.main=gsap.timeline({paused:true});</script></body></html>`)
