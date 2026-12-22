# The body as one smooth implicit surface: side profile, half-width map and nose / tail / roof curvature, all as fitted parameters.
import os; os.environ.setdefault('XLA_FLAGS','--xla_cpu_multi_thread_eigen=true')
import numpy as np, json, jax, jax.numpy as jnp
jax.config.update('jax_enable_x64',True)
CAM=json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),'fit/cams.json'))); DIM={'Kwid':(3.731,1.579,1.474,2.422),'Kiger':(3.99,1.75,1.605,2.5),'Triber':(3.99,1.739,1.643,2.636),'Duster':(4.343,1.813,1.659,2.657)}
PROF={
'Kwid':[(163,647),(140,638),(118,622),(113,605),(113,588),(117,560),(124,535),(134,510),(142,488),(147,466),(163,437),(185,411),(214,378),(240,349),(243,346),(246,334),(262,330),(310,323),(370,319),(440,316),(510,315),(600,316),(650,319),(700,328),(750,347),(800,373),(850,403),(890,428),(907,437),(960,442),(1020,452),(1060,461),(1088,473),(1110,487),(1130,505),(1138,525),(1140,548),(1137,590),(1134,628),(1141,640),(1134,655),(1112,665),(1080,672)],
'Kiger':[(245,618),(212,612),(182,598),(180,560),(178,522),(184,502),(190,470),(195,440),(203,420),(212,408),(235,396),(262,382),(290,365),(316,351),(300,349),(283,341),(300,337),(340,331),(400,327),(480,322),(570,321),(640,324),(690,332),(740,350),(790,376),(840,404),(872,421),(900,427),(960,434),(1010,444),(1050,458),(1075,474),(1088,492),(1094,515),(1097,550),(1098,590),(1102,613),(1085,625),(1040,634)],
'Triber':[(232,621),(200,612),(178,603),(177,580),(177,551),(183,511),(187,485),(189,445),(190,425),(203,401),(225,370),(239,347),(245,335),(250,325),(285,319),(340,314),(420,310),(500,309),(580,311),(650,317),(700,325),(750,341),(800,363),(850,391),(900,422),(925,434),(980,440),(1030,450),(1060,460),(1080,473),(1090,490),(1093,508),(1098,522),(1101,540),(1102,580),(1103,610),(1107,622),(1090,631),(1050,635)],
'Duster':[(208,603),(150,592),(133,574),(131,535),(140,523),(147,516),(147,500),(147,450),(148,420),(156,404),(172,388),(195,365),(214,347),(220,341),(215,326),(213,318),(250,310),(300,304),(380,299),(460,298),(540,299),(620,302),(670,308),(720,322),(770,345),(820,376),(850,400),(875,408),(940,409),(1000,415),(1050,421),(1080,431),(1105,445),(1122,462),(1128,485),(1133,500),(1138,506),(1143,530),(1141,560),(1135,590),(1118,605),(1080,625)]}
# rear roof edge / spoiler lip, set by hand (z, y): too small for the outline fit to settle
TAIL={'Kwid':{13:(1.435,1.272),14:(1.402,1.302),15:(1.455,1.336),16:(1.385,1.392)},'Kiger':{13:(1.43,1.370),14:(1.52,1.404),15:(1.584,1.426),16:(1.518,1.441)},'Triber':{11:(1.712,1.357),12:(1.645,1.440),13:(1.712,1.476),14:(1.63,1.553)},'Duster':{13:(1.788,1.428),14:(1.805,1.488),15:(1.900,1.514),16:(1.80,1.558)}}
def cam(m,v):
    az,el,dist,f,ox,oy=CAM[m]['cams'][v]
    d=np.array([np.sin(az)*np.cos(el),np.sin(el),-np.cos(az)*np.cos(el)]); fw=-d; rt=np.cross(fw,[0,1,0]); rt/=np.linalg.norm(rt); up=np.cross(rt,fw)
    return np.array([0,.8,0])+d*dist+rt*ox+up*oy,fw,rt,up,f
def proj(P,c):
    e,fw,rt,up,f=c; q=P-e; z=q@fw; return np.stack([640+f*(q@rt)/z,480-f*(q@up)/z],-1)
def projJ(P,c):   # d(uv)/dP  (N,2,3)
    e,fw,rt,up,f=c; q=P-e; z=(q@fw)[:,None]; a=(q@rt)[:,None]; b=(q@up)[:,None]
    return np.stack([f*(rt/z-a*fw/z**2),-f*(up/z-b*fw/z**2)],1)
def ray(uv,c):
    e,fw,rt,up,f=c; d=fw+((uv[:,:1]-640)/f)*rt-((uv[:,1:]-480)/f)*up; return e,d/np.linalg.norm(d,axis=1,keepdims=True)
def bs(t,n):      # uniform cubic b-spline basis, t in [0,1], n coefs -> (N,n)
    s=jnp.clip(t,0,1)*(n-3); i=jnp.clip(jnp.floor(s),0,n-4).astype(int); u=s-i
    w=jnp.stack([(1-u)**3,3*u**3-6*u**2+4,-3*u**3+3*u**2+3*u+1,u**3],-1)/6
    k=jnp.arange(n); return sum(jnp.where(k==(i[...,None]+j),w[...,j:j+1],0.) for j in range(4))
NZ,NY=18,14; ZL=2.35; YR=(.1,1.75); NB=6; NC=10; NK=10
class Body:
    def __init__(s,m,sub=2,floor=True):
        s.floor=floor; s.m=m; W=DIM[m][1]/2; s.W=W; c=cam(m,'side'); e,d=ray(np.array(PROF[m],float),c); P=e+d*((0-e[0])/d[:,0])[:,None]
        zy=P[:,[2,1]]; bot=.13; s.yc={'Kwid':.235,'Kiger':.215,'Triber':.205,'Duster':.265}[m]; a=zy[0];b=zy[-1]
        zy=np.vstack([zy,[[b[0]+.12,bot-.02],[0.0,bot-.02],[a[0]-.12,bot-.02]]]); s.zy0=zy; n=len(zy); s.n=n
        # corner preserving subdivision matrix (2x chaikin-like cubic; corners sharper than 35deg kept)
        dirs=np.roll(zy,-1,0)-zy; dirs/=np.linalg.norm(dirs,axis=1,keepdims=True); ang=np.degrees(np.arccos(np.clip((dirs*np.roll(dirs,1,0)).sum(1),-1,1)))
        B=np.eye(n); corner=ang>38
        for _ in range(sub):
            N=len(B); Bn=np.zeros((2*N,n)); cn=np.zeros(2*N,bool)
            for i in range(N):
                Bn[2*i]=B[i] if corner[i] else .75*B[i]+.125*(B[i-1]+B[(i+1)%N]); Bn[2*i+1]=.5*(B[i]+B[(i+1)%N]); cn[2*i]=corner[i]
            B,corner=Bn,cn
        s.B=jnp.array(B); t=np.roll(zy,-1,0)-np.roll(zy,1,0); s.nr=jnp.array(np.stack([t[:,1],-t[:,0]],1)/np.linalg.norm(t,axis=1,keepdims=True))
        if ((s.zy0-s.zy0.mean(0))*np.array(s.nr)).sum()<0: s.nr=-s.nr
        o=TAIL[m]; s.oi=jnp.array(list(o)); s.ov=jnp.array(list(o.values())); s.z0=jnp.array(zy)
        zg=np.linspace(-ZL,ZL,NZ); yg=np.linspace(*YR,NY); Zg,Yg=np.meshgrid(zg,yg,indexing='ij')
        belt=1.05; w=W-.035*np.clip((.75-Yg)/.5,0,2)**2-np.clip(Yg-.9,0,.15)*.35-np.clip(Yg-belt,0,1)*.33
        w=w-.10*np.clip((np.abs(Zg)-1.4)/.8,0,2)**2
        s.i=dict(S=(0,NZ*NY)); k=NZ*NY
        for nm,l in (('off',n),('bf',NB),('br',NB),('cr',NC),('kr',NK),('px',2)): s.i[nm]=(k,k+l); k+=l
        th=np.zeros(k); s.N=k
        s.set(th,'S',w.ravel()); s.set(th,'bf',.28); s.set(th,'br',.14); s.set(th,'cr',.045); s.set(th,'kr',.09); s.set(th,'px',3.0); s.th0=th.copy()
        s.f=jax.jit(lambda X,t: s._f(X,t)); g=jax.grad(lambda x,t: s._f(x[None],t)[0]); s.gx=jax.jit(jax.vmap(g,(0,None))); gt=jax.grad(lambda t,x: s._f(x[None],t)[0]); s.gt=jax.jit(jax.vmap(gt,(None,0)))
    def set(s,th,n,v): a,b=s.i[n]; th[a:b]=v
    def g(s,th,n): a,b=s.i[n]; return th[a:b]
    def _f(s,X,t):
        x=jnp.sqrt(X[:,0]**2+1e-8); y=X[:,1]; z=X[:,2]
        S=((bs((z+ZL)/(2*ZL),NZ)@s.g(t,'S').reshape(NZ,NY))*bs((y-YR[0])/(YR[1]-YR[0]),NY)).sum(-1)
        q=x/.85; tf=jnp.clip((-z-.7)/1.2,0,2); tr=jnp.clip((z-.7)/1.2,0,2); by=bs((y-.2)/1.4,NB); p=s.g(t,'px')
        zp=z-tf**2*(3-jnp.clip(tf,0,1)*2)/1.0*(by@s.g(t,'bf'))*q**p[0]*jnp.where(tf>1,1/jnp.maximum(tf,1e-6)**2,1.)+tr**2*(3-jnp.clip(tr,0,1)*2)*(by@s.g(t,'br'))*q**p[1]*jnp.where(tr>1,1/jnp.maximum(tr,1e-6)**2,1.)
        bz=bs((z+ZL)/(2*ZL),NC); yp=y+(bz@s.g(t,'cr'))*q**2.4*jnp.clip((y-.6)/.3,0,1)
        Q=s.B@((s.z0+s.nr*s.g(t,'off')[:,None]).at[s.oi].set(s.ov)); d=s.poly(jnp.stack([zp,yp],-1),Q)
        k=jnp.maximum(bs((z+ZL)/(2*ZL),NK)@s.g(t,'kr'),.02); a=x-S
        o=jnp.maximum(a,d)+jnp.maximum(k-jnp.abs(a-d),0)**2/(4*k)
        return jnp.maximum(o,s.yc-y) if s.floor else o
    def poly(s,p,Q):
        A=Q; Bq=jnp.roll(Q,-1,0); e=Bq-A; w=p[:,None]-A; h=jnp.clip((w*e).sum(-1)/((e*e).sum(-1)+1e-12),0,1); r=w-e*h[...,None]
        d=jnp.sqrt((r*r).sum(-1).min(1)+1e-12); c=(A[:,1]>p[:,None,1])!=(Bq[:,1]>p[:,None,1])
        xi=A[:,0]+(p[:,None,1]-A[:,1])*e[:,0]/jnp.where(jnp.abs(e[:,1])<1e-12,1e-12,e[:,1]); ins=((c&(p[:,None,0]<xi)).sum(1)%2)==1
        return jnp.where(ins,-d,d)
    def ev(s,X,t,fn=None,ch=20000):
        fn=fn or s.f; o=[]
        for i in range(0,len(X),ch):
            x=X[i:i+ch]; k=len(x)
            if k<ch: x=np.vstack([x,np.repeat(x[-1:],ch-k,0)])
            o.append(np.asarray(fn(jnp.array(x),jnp.array(t)))[:k])
        return np.concatenate(o)
    def mesh(s,t,h=.03,newton=2):
        from skimage.measure import marching_cubes
        x=np.arange(-h*1.5,s.W+.08,h); y=np.arange(.12,1.8,h); z=np.arange(-2.4,2.4,h); G=np.stack(np.meshgrid(x,y,z,indexing='ij'),-1)
        F=s.ev(G.reshape(-1,3),t,ch=60000).reshape(G.shape[:3]); V,T,_,_=marching_cubes(F,0,spacing=(h,h,h)); V+=[x[0],y[0],z[0]]
        for _ in range(newton):
            g=s.ev(V,t,s.gx); V=V-(s.ev(V,t)/np.maximum((g*g).sum(1),.2))[:,None]*g
        return V,T
