// Step 7: simplify to the four detail levels, scale to the exact catalogue size and pack data/3d/cars/models/<model>.bin.
// Run in the folder with the raw_* files, with `npm i meshoptimizer` done there; output in out/.
import fs from "fs"; import { MeshoptSimplifier as S } from "meshoptimizer"; await S.ready;
const rd=(f)=>{const b=fs.readFileSync(f),n=b.readUInt32LE(0),t=b.readUInt32LE(4);let o=8;const F=(k)=>{const a=new Float32Array(b.buffer.slice(b.byteOffset+o,b.byteOffset+o+k*4));o+=k*4;return a;};const V=F(n*3),N=F(n*3),C=F(n);const T=new Uint32Array(b.buffer.slice(b.byteOffset+o,b.byteOffset+o+t*12));return{V,N,C,T};};
const cat=(...M)=>{let v=0,t=0;for(const m of M){v+=m.C.length;t+=m.T.length;}const r={V:new Float32Array(v*3),N:new Float32Array(v*3),C:new Float32Array(v),T:new Uint32Array(t)};let a=0,b=0;for(const m of M){r.V.set(m.V,a*3);r.N.set(m.N,a*3);r.C.set(m.C,a);for(let i=0;i<m.T.length;i++)r.T[b+i]=m.T[i]+a;a+=m.C.length;b+=m.T.length;}return r;};
const simp=(m,tris,err,wn,flags)=>{const n=m.C.length,A=new Float32Array(n*4);for(let i=0;i<n;i++){A[i*4]=m.N[i*3];A[i*4+1]=m.N[i*3+1];A[i*4+2]=m.N[i*3+2];A[i*4+3]=m.C[i];}
 const[ix,e]=S.simplifyWithAttributes(m.T,m.V,3,A,4,[wn,wn,wn,1],null,Math.min(m.T.length,Math.round(tris)*3),err,["ErrorAbsolute",...(flags||[])]);return{...m,T:ix,e};};
const mir=(m)=>{const n=m.C.length,r={V:m.V.slice(),N:m.N.slice(),C:m.C,T:new Uint32Array(m.T.length)};for(let i=0;i<n;i++){r.V[i*3]*=-1;r.N[i*3]*=-1;}for(let i=0;i<m.T.length;i+=3){r.T[i]=m.T[i];r.T[i+1]=m.T[i+2];r.T[i+2]=m.T[i+1];}return cat(m,r);};
const flt=(m,f)=>{const T=[];for(let i=0;i<m.T.length;i+=3)if(f(m,i))T.push(m.T[i],m.T[i+1],m.T[i+2]);return{...m,T:Uint32Array.from(T)};};
const out={},rep={};
for(const name of ["Kwid","Kiger","Triber","Duster"]){
 const J=JSON.parse(fs.readFileSync(`raw_${name}.json`)),cls=J.classes,id=(k)=>cls.findIndex(c=>c[0]===k);
 const hi=rd(`raw_${name}_body.bin`),lo=rd(`raw_${name}_lo.bin`),ex=rd(`raw_${name}_ex.bin`),wh=rd(`raw_${name}_wh.bin`);
 const exl=cat(ex); const h=simp(hi,30000,.0010,.05),f=simp(cat(lo,ex),1700,.03,.05,["Prune"]),m=simp(cat(lo,ex),620,.05,.05,["Prune"]),fa=simp(lo,300,.09,.05,["Prune"]);
 const D={hero:cat(mir(cat(h,ex)),wh),fleet:mir(f),mid:mir(m),far:mir(fa)};
 const W={}; ["hero","fleet","mid","far"].forEach((k,i)=>W[k]=rd(`raw_${name}_w${i}.bin`));
 // exact catalogue size: length, width, height (rails included, aerial and fin not), centred on the footprint
 const DM={Kwid:[3.731,1.579,1.474],Kiger:[3.99,1.75,1.605],Triber:[3.99,1.739,1.643],Duster:[4.343,1.813,1.659]}[name];let lo3=[9,9,9],hi3=[-9,-9,-9];
 for(const M of [hi,...(["Kiger","Triber","Duster"].includes(name)?[flt(ex,(m,i)=>m.C[m.T[i]]===id("pla"))]:[])])for(const v of M.T)for(let a=0;a<3;a++){const x=M.V[v*3+a];if(x<lo3[a])lo3[a]=x;if(x>hi3[a])hi3[a]=x;}
 const sx=DM[1]/2/hi3[0],sy=DM[2]/hi3[1],sz=DM[0]/(hi3[2]-lo3[2]),cz=(hi3[2]+lo3[2])/2;console.log(name,"size fit",sx.toFixed(4),sy.toFixed(4),sz.toFixed(4));
 for(const k in D){const V=D[k].V;for(let i=0;i<V.length;i+=3){V[i]*=sx;V[i+1]*=sy;V[i+2]=(V[i+2]-cz)*sz;}}
 J.hz=J.hz.map(z=>(z-cz)*sz);J.hy=J.r;
 const chunks=[];let off=0;const put=(a)=>{const b=Buffer.from(a.buffer,a.byteOffset,a.byteLength),pad=(4-b.length%4)%4;chunks.push(b,Buffer.alloc(pad));const o=off;off+=b.length+pad;return o;};
 const pk=(M,keep)=>{const mp=new Map(),V=[],N=[],C=[],T=[];for(let i=0;i<M.T.length;i+=3){if(!keep(M.C[M.T[i]]))continue;for(let j=0;j<3;j++){const v=M.T[i+j];let q=mp.get(v);if(q===undefined){q=C.length;mp.set(v,q);for(let a=0;a<3;a++){V.push(Math.round(M.V[v*3+a]*10000));N.push(Math.round(Math.max(-1,Math.min(1,M.N[v*3+a]))*127));}N.push(0);C.push(M.C[v]);}T.push(q);}}
  const big=C.length>65535;return{n:C.length,t:T.length/3,p:put(Int16Array.from(V)),q:put(Int8Array.from(N)),c:put(Uint8Array.from(C)),i:put(big?Uint32Array.from(T):Uint16Array.from(T)),big};};
 const P=id("P"),R=id("R"),lod={};
 for(const k in D)lod[k]={body:pk(D[k],c=>c===P),roof:pk(D[k],c=>c===R),glass:pk(D[k],c=>c!==P&&c!==R),wheel:pk(W[k],()=>true)};
 rep[name]=Object.fromEntries(Object.entries(lod).map(([k,l])=>[k,[l.body.t,l.roof.t,l.glass.t,l.wheel.t].join("/")]));
 const wx=J.W-{Kwid:.165,Kiger:.195,Triber:.185,Duster:.215}[name]/2-.022,head={name,iou:JSON.parse(fs.readFileSync(`iou_${name}.json`)),r:J.r,wheels:J.hz.flatMap(z=>[[-wx,J.hy,z],[wx,J.hy,z]]),classes:cls.map(c=>c[1]||null),lod};
 let hj=Buffer.from(JSON.stringify(head));hj=Buffer.concat([hj,Buffer.alloc((4-hj.length%4)%4,32)]);const l=Buffer.alloc(4);l.writeUInt32LE(hj.length);fs.mkdirSync("out",{recursive:true});fs.writeFileSync(`out/${name.toLowerCase()}.bin`,Buffer.concat([l,hj,...chunks]));rep[name].kB=Math.round((off+hj.length)/1024);rep[name].err=[h.e,f.e,m.e,fa.e].map(x=>+x.toFixed(4));
}
console.log(JSON.stringify(rep,null,1));
