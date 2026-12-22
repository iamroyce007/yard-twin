# Step 3: fit the body to the outlines in the three pictures. python3 fit.py Kiger 30  (WARM=1 starts from the saved fit)
import sys, cv2, time, os
FD=os.path.join(os.path.dirname(os.path.abspath(__file__)),'fit')
WARM=os.environ.get('WARM')
from body import *
from scipy.spatial import cKDTree
OVER={k:None for k in DIM}
for k in DIM: L,_,_,wb=DIM[k]; fo={'Kwid':.67,'Kiger':.80,'Triber':.665,'Duster':.845}[k]; OVER[k]=(L-wb-fo+wb/2,fo+wb/2)
VW=['side','34','rear34']
# ignore boxes (x0,y0,x1,y1) for silhouette [rails, aerials, mirrors]; under = lower polyline for silhouette
IGN={'Kwid':{'side':[(500,150,700,322),(850,410,930,440)],'34':[(570,120,620,292),(1020,470,1100,800)],'rear34':[(660,120,730,300),(925,390,985,445)]},
'Kiger':{'side':[(325,300,705,345),(210,378,245,402),(860,410,925,430)],'34':[(365,300,760,345),(1055,480,1100,560)],'rear34':[(330,300,760,340),(180,325,350,350),(835,380,890,425)]},
'Triber':{'side':[(290,200,735,330),(890,415,945,440)],'34':[(355,200,765,340)],'rear34':[(310,195,775,335),(855,390,915,445)]},
'Duster':{'side':[(845,395,895,415)],'34':[],'rear34':[(850,375,905,420),(215,310,300,340)]}}
UND={'Kwid':{'side':[(0,640),(150,640),(175,300),(1070,300),(1110,655),(1280,655)],'34':[(0,470),(165,470),(700,440),(1000,640),(1280,640)],'rear34':[(0,610),(180,610),(400,500),(1000,500),(1280,500)]},
'Kiger':{'side':[(0,606),(200,606),(230,300),(1020,300),(1075,622),(1280,622)],'34':[(0,500),(280,500),(700,440),(960,630),(1280,630)],'rear34':[(0,590),(200,590),(400,500),(900,470),(1280,470)]},
'Triber':{'side':[(0,606),(200,606),(230,300),(1020,300),(1075,622),(1280,622)],'34':[(0,500),(280,500),(700,440),(960,630),(1280,630)],'rear34':[(0,600),(200,600),(400,500),(900,470),(1280,470)]},
'Duster':{'side':[(0,592),(170,592),(230,300),(1020,300),(1085,612),(1280,612)],'34':[(0,460),(280,460),(700,440),(960,610),(1280,610)],'rear34':[(0,580),(200,580),(400,500),(900,460),(1280,460)]}}
MIR={'Kwid':[(800,400,860,475)],'Kiger':[(745,385,815,435)],'Triber':[(790,395,850,450)],'Duster':[(750,375,815,425)]}
def contour(mask,step=3,sm=2):
    o=[]
    for c in cv2.findContours(mask.astype(np.uint8),cv2.RETR_LIST,cv2.CHAIN_APPROX_NONE)[0]:
        c=c[:,0].astype(float); n=len(c)
        if n<40: continue
        c=np.stack([np.convolve(np.r_[c[-6:,i],c[:,i],c[:6,i]],np.ones(5)/5,'same')[6:-6] for i in (0,1)],1)
        t=np.roll(c,-4,0)-np.roll(c,4,0); t/=np.linalg.norm(t,axis=1,keepdims=True)+1e-9; nn=np.stack([t[:,1],-t[:,0]],1)
        p=(c+nn*3).round().astype(int); ins=mask[np.clip(p[:,1],0,959),np.clip(p[:,0],0,1279)]; nn[ins]*=-1
        o.append(np.hstack([c,nn])[::step])
    return np.vstack(o)
def inbox(p,B): return np.any([(p[:,0]>b[0])&(p[:,1]>b[1])&(p[:,0]<b[2])&(p[:,1]<b[3]) for b in B],0) if len(B) else np.zeros(len(p),bool)
def data(m):
    D={}
    for v in VW:
        L=np.load(f'lab_{m}_{v}.npz'); sil=L['sil'].copy(); sil[:470]=cv2.morphologyEx(sil.astype(np.uint8),cv2.MORPH_CLOSE,np.ones((13,13),np.uint8))[:470]>0; ps=L['ps']
        n,l,s,_=cv2.connectedComponentsWithStats((~sil).astype(np.uint8),connectivity=4); fill=sil.copy()
        for i in range(1,n):
            if s[i,4]<60000: fill|=l==i
        c=contour(fill,3); U=np.array(UND[m][v]); k=(c[:,1]<np.interp(c[:,0],U[:,0],U[:,1]))&~inbox(c,IGN[m][v])&(c[:,0]>5)&(c[:,0]<1275)&(c[:,1]>5)
        D[v]=dict(sil=c[k],lab=contour(ps,2 if v=='side' else 1),fill=fill)
    c=D['side']['lab']; D['side']['lab']=c[~inbox(c,MIR[m])]
    return D
def raysurf(b,t,uv,c,X=None):
    e,d=ray(uv,c)
    if X is None: X=e+d*((b.W-.05-e[0])/d[:,0])[:,None]
    ok=np.ones(len(X),bool)
    for _ in range(12):
        f=b.ev(X,t); g=(b.ev(X,t,b.gx)*d).sum(1); st=np.where(np.abs(g)>.15,-f/np.where(np.abs(g)<1e-6,1e-6,g),0); X=X+d*np.clip(st,-.08,.08)[:,None]
    return X,d,np.abs(b.ev(X,t))<1e-3
def fit(m,iters=22,h=.035,verbose=True):
    b=Body(m); D=data(m); t=b.th0.copy()
    if os.path.exists(os.path.join(FD,f'th_{m}.npy')) and WARM: t=np.load(os.path.join(FD,f'th_{m}.npy'))
    C={v:cam(m,v) for v in VW}
    # priors
    A=[];r0=[];
    def reg(rows,w,ref): A.append((rows,w,ref))
    Sg=np.arange(NZ*NY).reshape(NZ,NY); rows=[]
    I=np.eye(b.N)
    d2z=[I[Sg[i-1,j]]-2*I[Sg[i,j]]+I[Sg[i+1,j]] for i in range(1,NZ-1) for j in range(NY)]; d2y=[I[Sg[i,j-1]]-2*I[Sg[i,j]]+I[Sg[i,j+1]] for i in range(NZ) for j in range(1,NY-1)]
    reg(np.array(d2z),60,0); reg(np.array(d2y),45,1)
    def sl(n): a,bb=b.i[n]; return I[a:bb]
    def d2(n): R=sl(n); return R[:-2]-2*R[1:-1]+R[2:]
    reg(I[:NZ*NY],3,1); reg(sl('off'),3,1); reg(d2('off')[:-3],14,0)
    for n,w,w2 in (('bf',10,30),('br',10,30),('cr',25,60),('kr',15,40),('px',.6,0)): reg(sl(n),w*.5,1); w2 and reg(d2(n),w2,0)
    for it in range(iters):
        V,T=b.mesh(t,h,1); g=b.ev(V,t,b.gx); gn=np.maximum((g*g).sum(1),.2)
        P=[];U=[];R=[]
        Vf=np.vstack([V,V*[-1,1,1]]); gf=np.vstack([g,g*[-1,1,1]]); 
        stat={}
        idx=[];co=[];rr=[]
        for v in VW:
            s=D[v]['sil']; p=proj(Vf,C[v]); J=projJ(Vf,C[v]); kt=cKDTree(p); 
            for c,near in zip(s,kt.query_ball_point(s[:,:2],22)):
                if not near: continue
                near=np.array(near); q=p[near]-c[:2]; tt=np.abs(q@np.array([-c[3],c[2]])); k=tt<4
                if not k.any(): continue
                near=near[k]; e=q[k]@c[2:]; a=np.argmax(e); i=near[a]
                if abs(e[a])>20: continue
                # residual e -> want 0 ; dX=-g f_theta/|g|^2
                co.append(-(c[2:]@J[i])@gf[i]/gn[i%len(V)]); idx.append(i%len(V)); rr.append(e[a]); 
            stat[v]=np.sqrt(np.mean(np.array(rr[-len(s):])**2)) if rr else 0
        ns=len(rr); X0=V[np.array(idx)]
        lab=D['side']['lab']; X,d,ok=raysurf(b,t,lab[:,:2],C['side']); G=b.ev(X,t,b.gx); lco=[];lx=[];lr=[]
        for v in ('34','rear34'):
            view=C[v][0]-X; view/=np.linalg.norm(view,axis=1,keepdims=True); vis=ok&((view*G).sum(1)/np.linalg.norm(G,axis=1)>.2)&((G*d).sum(1)<-.35)
            p=proj(X,C[v]); J=projJ(X,C[v]); L=D[v]['lab']; kt=cKDTree(L[:,:2])
            cn=(np.einsum('nij,nj->ni',projJ(X+0,C[v]),np.zeros_like(X)))
            dd,ii=kt.query(p,distance_upper_bound=14 if it<8 else 8)
            for i in np.where(vis&np.isfinite(dd))[0]:
                n=L[ii[i],2:]; e=(p[i]-L[ii[i],:2])@n
                lco.append(-(n@J[i])@d[i]/(G[i]@d[i])); lx.append(i); lr.append(e)
        lr=np.array(lr); Xl=X[np.array(lx)]
        TX=np.vstack([X0,Xl]); Jt=b.ev2(TX,t); w=np.r_[np.full(ns,.35),np.full(len(lr),.3)]; e=np.r_[rr,lr]; w=w/np.sqrt(1+(e/4)**2)
        M=Jt*np.r_[co,lco][:,None]*w[:,None]; y=e*w; H=M.T@M; gg=M.T@y
        for rows,ww,ref in A: H+=ww**2*rows.T@rows; gg+=ww**2*rows.T@(rows@(t-(b.th0 if ref else 0)))
        L=DIM[m][0]
        for sg in (1,-1):
            i=np.argmax(sg*V[:,2]); jt=-sg*b.ev2(V[i:i+1],t)[0]*g[i,2]/gn[i]
            zc=CAM[m]['zo']+OVER[m][0 if sg>0 else 1]*sg; ww=250; ee=sg*(V[i,2]-zc); H+=ww**2*np.outer(jt,jt); gg+=ww**2*jt*ee
        H+=np.eye(b.N)*4; dt=-np.linalg.solve(H,gg); dt=dt*min(1,.06/np.abs(dt[:b.i['px'][0]]).max()); t=t+dt
        a,bb=b.i['kr']; t[a:bb]=np.clip(t[a:bb],.03,.4); a,bb=b.i['px']; t[a:bb]=np.clip(t[a:bb],1.7,6)
        if verbose and it%4==1 or it==iters-1: print(m,it,'sil rms %.2f med %.2f | lab rms %.2f med %.2f n %d'%(np.sqrt(np.mean(np.array(rr)**2)),np.median(np.abs(rr)),np.sqrt((lr**2).mean()),np.median(np.abs(lr)),len(lr)),'step %.3f'%np.abs(dt).max(),flush=True)
    np.save(os.path.join(FD,f'th_{m}.npy'),t); return b,t,D
Body.ev2=lambda s,X,t: np.concatenate([np.asarray(s.gt(jnp.array(t),jnp.array(X[i:i+1000]))) for i in range(0,len(X),1000)])
if __name__=='__main__':
    m=sys.argv[1]; t0=time.time(); b,t,D=fit(m,int(sys.argv[2]) if len(sys.argv)>2 else 22); print('t',time.time()-t0)
    for n in ('bf','br','cr','kr','px','off'): print(n,np.round(b.g(t,n),3))
