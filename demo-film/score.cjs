const fs=require('fs'),rate=44100,n=rate*60,b=Buffer.alloc(2*n)
const notes=[[38,45,53,57,64],[34,41,50,57,60],[36,43,52,55,62],[31,38,46,53,57],[34,41,50,53,60],[36,43,50,55,64],[38,45,53,57,64],[41,48,55,60,64],[36,43,52,55,62],[38,45,53,57,64]]
let seed=317
for(let i=0;i<n;i++){
 let t=i/rate,k=Math.floor(t/6),ch=notes[k],u=t%6,v=t%.5,w=t%.25,s=Math.sin,P=2*Math.PI
 let tone=(m,x,d=0)=>s(P*(440*2**((m-69)/12)+d)*x)
 let y=0
 for(let m of ch)y+=(tone(m,u)+tone(m,u,.24))*.051*Math.min(1,u*3,(6-u)*2)
 let m=ch[[1,3,2,4,1,2,4,3][Math.floor(t*4)%8]]+12
 y+=tone(m,w)*.129*Math.exp(-13*w)*Math.min(1,w*220)*Math.min(1,(.25-w)*100)
 y+=.35*s(P*(48*v+1.7*(1-Math.exp(-36*v))))*Math.exp(-12*v)
 seed=(1664525*seed+1013904223)>>>0
 y+=(seed/2**32-.5)*(.085*Math.exp(-50*w)+.10*Math.exp(-4*u)+.055*u**6/46656)
 y+=.36*s(P*(37*u+2*(1-Math.exp(-22*u))))*Math.exp(-2.9*u)
 b.writeInt16LE(28000*Math.tanh(y)*Math.min(1,(60-t)/1.25,t*80),i*2)
}
fs.writeFileSync('/private/tmp/bnl-score.raw',b)
