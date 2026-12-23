# Step 4: cut the fitted surface along the outlines so every area is its own flat true colour with a crisp edge.
import sys, json, cv2
from body import *
from detail import *
from scipy.ndimage import map_coordinates, gaussian_filter, distance_transform_edt as edt
import mapbox_earcut as ec
from lab import clean
# colour (sRGB), roughness, metalness of every trim class
CLS={'blk':(0x0b0c0e,.18,0),'pla':(0x2a2b2d,.75,0),'dpl':(0x131415,.85,0),'gls':(0x141a20,.12,.0),'sil':(0xc9ccd0,.35,.35),'gry':(0x8f9296,.45,.3),'gry2':(0x4a4d51,.4,.1),'lens':(0xd3dae0,.12,.1),'drl':(0xffffff,.2,0),'hsg':(0x3a4047,.15,.1),'red':(0xb31018,.2,0),'drd':(0x5e0a0e,.25,0),'plt':(0xf0f0ea,.5,0),'chr':(0xe6e8ea,.3,.15),'tyr':(0x17181a,.92,0),'dsk':(0x3b3e42,.5,.6),'rimk':(0x131416,.3,.4),'rimg':(0x8a8d92,.4,.35)}
ID=['P','R']+list(CLS)
I={k:i for i,k in enumerate(ID)}
class Mesh:
    def __init__(s,b,t,V,T): s.b=b;s.t=t;s.V=V;s.T=T;s.L=np.zeros(len(T),int);s.O=np.zeros(len(T)); g=b.ev(V,t,b.gx); s.N=g/np.linalg.norm(g,axis=1,keepdims=True)
    def edges(s):
        T=s.T; E=np.sort(np.stack([T[:,[0,1]],T[:,[1,2]],T[:,[2,0]]],1).reshape(-1,2),1); k=E[:,0].astype(np.int64)*len(s.V)+E[:,1]; u,ix,inv=np.unique(k,return_index=True,return_inverse=True); return E[ix],inv.reshape(-1,3)
    def split(s,E,inv,mark,P):
        n0=len(s.V); nn=s.N[E[mark]].sum(1); s.N=np.vstack([s.N,nn/np.linalg.norm(nn,axis=1,keepdims=True)]); vid=np.full(len(E),-1); vid[mark]=n0+np.arange(mark.sum()); s.V=np.vstack([s.V,P]); m=vid[inv]; T=s.T; nt=[];src=[]
        c=(m>=0).sum(1); k=c==0; nt.append(T[k]); src.append(np.where(k)[0])
        for r in range(3):
            a,bb,cc=T[:,r],T[:,(r+1)%3],T[:,(r+2)%3]; e0,e1,e2=m[:,r],m[:,(r+1)%3],m[:,(r+2)%3]
            k=np.where((c==1)&(e0>=0))[0]; nt+= [np.stack([a[k],e0[k],cc[k]],1),np.stack([e0[k],bb[k],cc[k]],1)]; src+=[k,k]
            k=np.where((c==2)&(e0>=0)&(e1>=0))[0]  # edges ab, bc cut: corner b
            nt+=[np.stack([e0[k],bb[k],e1[k]],1),np.stack([a[k],e0[k],e1[k]],1),np.stack([a[k],e1[k],cc[k]],1)]; src+=[k]*3
        k=np.where(c==3)[0]; a,bb,cc=T[k].T; x,y,z=m[k].T; nt+=[np.stack([a,x,z],1),np.stack([x,bb,y],1),np.stack([z,y,cc],1),np.stack([x,y,z],1)]; src+=[k]*4
        src=np.concatenate(src); s.T=np.concatenate(nt); s.L=s.L[src]; s.O=s.O[src]
        return n0
    def proj_surf(s,P,n=2):
        ch=1000 if len(P)<4000 else 20000
        for _ in range(1):
            g=s.b.ev(P,s.t,s.b.gx,ch=ch); P=P-np.clip(s.b.ev(P,s.t,ch=ch)/np.maximum((g*g).sum(1),.3),-.01,.01)[:,None]*g
        return P
    def refine(s,dist,Lmax,times=1):
        for _ in range(times):
            d=dist(s.V,s.N); E,inv=s.edges(); l=np.linalg.norm(s.V[E[:,0]]-s.V[E[:,1]],axis=1); a=np.abs(d[E]); mk=(l>Lmax)&(np.nanmin(np.where(np.isnan(a),9,a),1)<l*.8)
            if not mk.any(): return
            s.split(E,inv,mk,s.proj_surf(s.V[E[mk]].mean(1),1))
    def cut(s,dist,eps=.0008,surf=True):
        d=dist(s.V,s.N); d[np.abs(d)<eps]=0; E,inv=s.edges(); a,b=d[E[:,0]],d[E[:,1]]; mk=(a*b<0)
        if mk.any():
            tt=a[mk]/(a[mk]-b[mk]); e=E[mk]; A,Bv=s.V[e[:,0]],s.V[e[:,1]]; lo=np.zeros(len(tt));hi=np.ones(len(tt)); sa=np.sign(a[mk])
            for _ in range(4):
                P=A+(Bv-A)*tt[:,None]; q=dist(P); q=np.where(np.isnan(q),0,q); same=np.sign(q)==sa; lo=np.where(same,tt,lo); hi=np.where(same,hi,tt); fa=a[mk]; tt=np.where(np.abs(q)<2e-4,tt,.5*(lo+hi))
            tt=np.clip(tt,.02,.98); P=A+(Bv-A)*tt[:,None]
            n0=s.split(E,inv,mk,s.proj_surf(P,1) if surf else P); d=np.r_[d,np.zeros(mk.sum())]
        dd=d[s.T]; bad=np.isnan(dd).any(1); S=np.nansum(dd,1); S[bad]=9; return S     # per-triangle side
    def cent(s): return s.V[s.T].mean(1)
def smoothline(P,n=2):
    P=np.array(P,float); closed=np.allclose(P[0],P[-1])
    for _ in range(n):
        if closed: Q=P[:-1]; R=np.roll(Q,-1,0); P=np.stack([.8*Q+.2*R,.2*Q+.8*R],1).reshape(-1,2); P=np.vstack([P,P[:1]])
        else: A,B_=P[:-1],P[1:]; P=np.vstack([P[:1],np.stack([.8*A+.2*B_,.2*A+.8*B_],1).reshape(-1,2)[1:-1],P[-1:]])
    return P
def polysd(uv,P):
    P=np.array(P,float); o=np.full(len(uv),99.); lo=P.min(0)-25; hi=P.max(0)+25; k=np.where(((uv>lo)&(uv<hi)).all(1))[0]
    if len(k)==0: return o
    p=uv[k]; A=P;Bq=np.roll(P,-1,0); e=Bq-A; w=p[:,None]-A; h=np.clip((w*e).sum(-1)/((e*e).sum(-1)+1e-12),0,1); r=w-e*h[...,None]; d=np.sqrt((r*r).sum(-1).min(1))
    c=(A[:,1]>p[:,None,1])!=(Bq[:,1]>p[:,None,1]); xi=A[:,0]+(p[:,None,1]-A[:,1])*e[:,0]/np.where(np.abs(e[:,1])<1e-9,1e-9,e[:,1]); ins=((c&(p[:,None,0]<xi)).sum(1)%2)==1
    o[k]=np.where(ins,-d,d); return o
def lined(uv,P):
    P=np.array(P,float); o=np.full(len(uv),99.)
    for a,b in zip(P[:-1],P[1:]):
        e=b-a; h=np.clip(((uv-a)@e)/(e@e),0,1); o=np.minimum(o,np.linalg.norm(uv-a-h[:,None]*e,axis=1))
    return o
def sided(uv,P):   # signed distance to an open line (sign = side), so the seam centre becomes a mesh edge
    P=np.array(P,float); o=np.full(len(uv),99.); sg=np.ones(len(uv))
    for a,b in zip(P[:-1],P[1:]):
        e=b-a; w=uv-a; h=np.clip((w@e)/(e@e),0,1); d=np.linalg.norm(w-h[:,None]*e,axis=1); k=d<o-1e-9; o=np.where(k,d,o); sg=np.where(k,np.sign(w[:,0]*e[1]-w[:,1]*e[0]),sg)
    return o*np.where(sg==0,1,sg)
def rnd(P,r=1.6):   # round polygon corners a little
    P=np.array(P,float); o=[]
    for i in range(len(P)):
        a,b,c=P[i-1],P[i],P[(i+1)%len(P)]; u=a-b;v=c-b;lu=np.linalg.norm(u);lv=np.linalg.norm(v); k=min(r,lu*.3,lv*.3); o+=[b+u/lu*k,b+v/lv*k]
    return np.array(o)
def bake(m,h=.022,seams=True,fine=.012):
    b=Body(m,3,False); t=np.load(os.path.join(os.path.dirname(os.path.abspath(__file__)),'fit',f'th_{m}.npy')); q=b.g(t,'off'); q[-8:-3]=np.convolve(np.r_[q[-8],q[-8:-3],q[-4]],np.ones(3)/3,'valid')*.5+q[-8:-3].mean()*.5; q[:4]=q[:4].mean(); V,T=b.mesh(t,h,4); M=Mesh(b,t,V,T); C={v:cam(m,v) for v in ('side','34','rear34')}; PX={v:C[v][4]/7.4 for v in C}
    if ((lambda n,c:(n*c).sum())(np.cross(V[T[:,1]]-V[T[:,0]],V[T[:,2]]-V[T[:,0]]),b.ev(V[T].mean(1),t,b.gx)))<0: M.T=M.T[:,::-1]
    # even out the normals (the profile is a fine polyline), keeping real creases
    E,_=M.edges(); nv=len(M.V); lap=lambda A,w:np.stack([np.bincount(E[:,0],w*A[E[:,1],q],nv)+np.bincount(E[:,1],w*A[E[:,0],q],nv) for q in range(3)],1)
    one=np.ones(len(E)); deg=np.bincount(E.ravel(),minlength=nv)[:,None]; sharp=(M.N[E[:,0]]*M.N[E[:,1]]).sum(1)<.80; near=np.zeros(nv,bool); near[E[sharp].ravel()]=True
    for _ in range(2): near[E[near[E].any(1)].ravel()]=True
    near&=np.abs(M.V[:,2])>1.15
    for i in range(16): d=lap(M.V,one)/deg-M.V; M.V[near]+=d[near]*(.55 if i%2==0 else -.45)      # iron out the grid steps along sharp lips
    f=np.cross(M.V[M.T[:,1]]-M.V[M.T[:,0]],M.V[M.T[:,2]]-M.V[M.T[:,0]]); Z=np.zeros((nv,3))
    for j in range(3): np.add.at(Z,M.T[:,j],f)
    Z/=np.linalg.norm(Z,axis=1,keepdims=True)+1e-12; M.N[near]=Z[near]
    for _ in range(14 if seams else 8):
        w=((M.N[E[:,0]]*M.N[E[:,1]]).sum(1)>.93).astype(float)[:,None]; Z=M.N*2
        for q in range(3): Z[:,q]+=np.bincount(E[:,0],w[:,0]*M.N[E[:,1],q],len(M.N))+np.bincount(E[:,1],w[:,0]*M.N[E[:,0],q],len(M.N))
        M.N=Z/np.linalg.norm(Z,axis=1,keepdims=True)
    S=M.cut(lambda P,N=None:P[:,1]-b.yc,surf=False); k=S>0; M.T=M.T[k];M.L=M.L[k];M.O=M.O[k]
    # keep x>=0
    S=M.cut(lambda P,N=None:P[:,0].copy(),surf=False); k=S>0; M.T=M.T[k];M.L=M.L[k];M.O=M.O[k]
    zo,wb,r=CAM[m]['zo'],DIM[m][3],CAM[m]['r']; hz=[zo-wb/2,zo+wb/2]; hy=r; Rw=r+.05
    def well(P,N=None):
        o=np.full(len(P),9.)
        for z in hz:
            dy=P[:,1]-hy; dz=np.abs(P[:,2]-z); d=np.where(dy>0,np.hypot(dz,dy),dz)-Rw; o=np.minimum(o,d)
        return o
    M.refine(well,fine*1.6,2); S=M.cut(well); c=M.cent(); k=~((S<0)&(c[:,0]>.42)&(np.minimum(np.abs(c[:,2]-hz[0]),np.abs(c[:,2]-hz[1]))<Rw+.05)&(c[:,1]<hy+Rw+.05)); M.T=M.T[k];M.L=M.L[k];M.O=M.O[k]
    # which picture speaks for a point: side, front or rear
    fz=hz[0]; rz=hz[1]; rk={'Kwid':.10,'Kiger':.19,'Triber':.18,'Duster':.24}[m]
    def dom(P,n):
        y=np.clip((P[:,1]-.62)/.25,0,1); zf=fz-(.46*(1-y)+.31*y); zr=rz+(.47*(1-y)+rk*y); g=np.zeros(len(P),int)     # 0 side 1 front 2 rear
        up=P[:,1]>.95
        g[(P[:,2]<zf)|((n[:,2]<-.33)&(P[:,2]<.3)&(P[:,1]>.8))|((n[:,1]>.6)&(P[:,2]<fz+.55))]=1; g[(P[:,2]>zr)|((n[:,2]>.33)&(P[:,2]>.6)&(P[:,1]>.8))]=2; return g
    VN=['side','34','rear34']
    def nrm(P): g=b.ev(P,t,b.gx); return g/np.linalg.norm(g,axis=1,keepdims=True)
    def viewd(v,fn,free=False):
        def f(P,n=None,free=free):
            if n is None: return fn(proj(P,C[v]))/PX[v]
            if free: d=fn(proj(P,C[v]))/PX[v]; d[(P[:,2]*(1 if v=='rear34' else -1)<.5)|(P[:,1]<.8)]=np.nan; return d
            w=C[v][0]-P; w/=np.linalg.norm(w,axis=1,keepdims=True); vis=(n*w).sum(1)>.04
            z=(P[:,2]<fz+1.3) if v=='34' else (P[:,2]>rz-1.3) if v=='rear34' else (n[:,0]>.12)
            d=fn(proj(P,C[v]))/PX[v]; d[~(vis&z)]=np.nan; return d
        return f
    def tdom(): 
        c=M.cent(); n=M.N[M.T].sum(1); n/=np.linalg.norm(n,axis=1,keepdims=True); return dom(c,n),c,n
    # paint / trim from the paint-change masks
    sd={}
    for v in VN:
        L=np.load(f'lab_{m}_{v}.npz'); src=(L['ps']|L['pd']) if m!='Kwid' else L['ps']; src=clean(src,{'side':150,'34':60,'rear34':1200}[v])
        src=bonnet(src,m) if v=='34' else src
        d=np.where(src,edt(src),-edt(~src)); sd[v]=gaussian_filter(np.clip(d,-12,12),1.3)
        ro=L['ps']&~L['pd']; ro=cv2.morphologyEx(ro.astype(np.uint8),cv2.MORPH_OPEN,np.ones((9,9),np.uint8))>0 if m=='Duster' else ro; d2=np.where(ro,edt(ro),-edt(~ro)); sd[v+'R']=gaussian_filter(np.clip(d2,-12,12),1.3)
    samp=lambda A:(lambda uv: map_coordinates(A,[uv[:,1],uv[:,0]],order=1,mode='nearest'))
    M.L[:]=I['P']
    for i,v in enumerate(VN):
        f=viewd(v,samp(sd[v])); M.refine(f,fine,2); S=M.cut(f); g,c,n=tdom(); k=(g==i)&(S<0)
        top=(n[:,1]>.55)&((c[:,1]>1.2)|(g==0)); M.L[k&~top]=I['pla']
    g,c,n=tdom()
    # everything dark above the belt on the side is glass surround
    belt={'Kwid':.94,'Kiger':1.0,'Triber':1.0,'Duster':1.06}[m]
    k=(M.L==I['pla'])&(c[:,1]>belt)&(n[:,0]>.5)&(np.abs(c[:,2])<1.75); M.L[k]=I['blk']
    # side fittings: handles / fender vents are gloss black and stand proud
    k=(M.L==I['pla'])&(c[:,1]>.70)&(c[:,1]<belt)&(n[:,0]>.7)&(c[:,2]>fz+.42)&(np.hypot(c[:,2]-rz,c[:,1]-hy)>.56)&(np.hypot(c[:,2]-fz,c[:,1]-hy)>.50)&(c[:,2]<rz+.1); M.L[k]=I['blk']; M.O[k]=.012
    k=(M.L==I['pla'])&(c[:,1]<.92)&(M.O==0); M.O[k]=.008
    def paint(v,cls,off,P,only=None,vi=None,free=False):
        f=viewd(v,lambda uv:polysd(uv,P),free); M.refine(f,fine*.9,2); S=M.cut(f); g,c,n=tdom(); k=(S<0)
        if vi is not None: k&=np.isin(g,vi)
        if only is not None: k&=only(c,n)
        M.L[k]=I[cls]; M.O[k]=off
    paint('34','gls',0,rnd(WS[m],4),only=lambda c,n:(n[:,2]<-.2)&(c[:,1]>.8)); paint('rear34','gls',0,rnd(RG[m],4),only=lambda c,n:(c[:,1]>.8)&(n[:,1]<.95)&(n[:,0]<.85)&(c[:,2]>.6),free=True)
    for P in PANE[m]: paint('side','gls',-.004,rnd(P,8),only=lambda c,n:(n[:,0]>.4))
    # dual-tone roof
    for i,v in enumerate(VN):
        f=viewd(v,samp(sd[v+'R'])); M.refine(f,fine*1.3,1); S=M.cut(f); g,c,n=tdom(); k=(g==i)&(S>0)&(M.L==I['P'])&(c[:,1]>belt-.06)&(c[:,2]>fz+.45); M.L[k]=I['R']
    g,c,n=tdom(); ym=V[:,1].max(); k=(M.L==I['P'])&(c[:,1]>ym-.16)&(n[:,1]>.35)&(c[:,2]>fz+.6); M.L[k]=I['R']
    for v,cl,o,P in DET[m]: paint(v,cl,o,rnd(P),vi=[1,0] if v=='34' else [2,0] if v=='rear34' else [0],only=(lambda c,n:(n[:,2]<-.12)) if v=='34' else (lambda c,n:n[:,2]>.12) if v=='rear34' else None)
    if m=='Kwid': g,c,n=tdom(); k=np.isin(M.L,(I['pla'],I['blk']))&(c[:,2]>rz-.08)&(c[:,1]>.80)&(c[:,1]<1.12)&(n[:,0]>.3); M.L[k]=I['red']; M.O[k]=0
    if m=='Duster': # body-colour door handles
        for P in ([(608,452),(662,451),(662,456),(608,458)],): paint('side','P',.02,rnd(P))
    if seams:
        for v,P in SEAM[m]: 
            P=smoothline(P); M.refine(viewd(v,lambda uv:lined(uv,P)),.014,2); M.cut(viewd(v,lambda uv:np.where(lined(uv,P)>6,np.nan,sided(uv,P))),eps=.0003); f=viewd(v,lambda uv:lined(uv,P)-.62); S=M.cut(f,eps=.0003); g,c,n=tdom(); k=(S<0)&((M.L==I['P']))&(g==VN.index(v)); M.L[k]=I['dpl']; M.O[k]=0
    g,c,n=tdom(); k=(((n[:,1]<-.35)&(c[:,1]<.5))|((c[:,1]<.36)&(g>0)))&(M.L==0); M.L[k]=I['pla']; M.O[k]=.008
    return b,t,M,dict(hz=hz,hy=hy,Rw=Rw,r=r,W=b.W,ymax=float(ym))
def bonnet(src,m):   # studio glare on the bonnet hides the paint change there: it is paint
    a=src.astype(np.uint8); cv2.fillPoly(a,[np.array(BON[m],np.int32)],1); return a>0
def finish(M,step=True):
    # each class is its own piece, moved in or out by its depth, with real side walls where the depth changes
    V,T,L=M.V,M.T,M.L; O=M.O if step else M.O*0; n=M.N.copy(); onx=np.abs(V[:,0])<1e-6; n[onx,0]=0; n/=np.linalg.norm(n,axis=1,keepdims=True)
    key=L*1000+np.round(O*2000).astype(int); out=[]
    for q in np.unique(key):
        k=key==q; u,inv=np.unique(T[k],return_inverse=True); out.append((L[k][0],V[u]+n[u]*O[k][0],n[u],inv.reshape(-1,3)))
    if step:
        E=np.stack([T[:,[0,1]],T[:,[1,2]],T[:,[2,0]]],1).reshape(-1,2); own=np.repeat(np.arange(len(T)),3); a=E.min(1).astype(np.int64)*len(V)+E.max(1); o=np.argsort(a,kind='stable'); a=a[o]; p=np.where(a[1:]==a[:-1])[0]; e1,e2=o[p],o[p+1]
        t1,t2=own[e1],own[e2]; k=np.abs(O[t1]-O[t2])>.0015; e1,t1,t2=e1[k],t1[k],t2[k]; hi=O[t1]>O[t2]; A,B_=E[e1,0],E[e1,1]
        # edge A->B belongs to t1; wall runs from the lower to the higher level, facing away from the higher piece
        lo_,hi_=np.minimum(O[t1],O[t2]),np.maximum(O[t1],O[t2]); A2=np.where(hi,A,B_); B2=np.where(hi,B_,A); cl=np.where(hi,L[t1],L[t2]); cl=np.where(cl<2,np.where(hi,L[t2],L[t1]),cl)
        P0=V[A2]+n[A2]*lo_[:,None];P1=V[B2]+n[B2]*lo_[:,None];P2=V[B2]+n[B2]*hi_[:,None];P3=V[A2]+n[A2]*hi_[:,None]; wn=np.cross(P1-P0,P3-P0); wn/=np.linalg.norm(wn,axis=1,keepdims=True)+1e-12
        for P_ in (P0,P1,P2,P3): P_+=wn*3e-5      # walls are separate sheets, so the simplifier can thin them
        # smooth along the wall
        for c in np.unique(cl):
            k=np.where(cl==c)[0]; m=len(k); acc=np.zeros((len(V),3)); np.add.at(acc,A2[k],wn[k]); np.add.at(acc,B2[k],wn[k]); f=lambda ix:(lambda z:np.where((z*wn[k]).sum(1,keepdims=True)>.8,z,wn[k]))(acc[ix]/(np.linalg.norm(acc[ix],axis=1,keepdims=True)+1e-12))
            na,nb=f(A2[k]),f(B2[k]); out.append((c,np.vstack([P0[k],P1[k],P2[k],P3[k]]),np.vstack([na,nb,nb,na]),np.vstack([np.stack([np.arange(m),np.arange(m)+m,np.arange(m)+2*m],1),np.stack([np.arange(m),np.arange(m)+2*m,np.arange(m)+3*m],1)])))
    return out
def mirror(parts): return parts+[(c,V*[-1,1,1],N*[-1,1,1],T[:,::-1]) for c,V,N,T in parts]
