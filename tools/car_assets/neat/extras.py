# Step 5: wheels, wheel wells, floor, mirrors, roof rails, aerial, fin, badges and lettering.
from bake import *
from shapely.geometry import Polygon, Point
from shapely.ops import unary_union
from shapely.affinity import rotate
def part(cls,V,T,smooth=True):
    V=np.asarray(V,float);T=np.asarray(T,int); f=np.cross(V[T[:,1]]-V[T[:,0]],V[T[:,2]]-V[T[:,0]])
    if smooth:
        N=np.zeros_like(V); 
        for j in range(3): np.add.at(N,T[:,j],f)
    else: V=V[T].reshape(-1,3); N=np.repeat(f,3,0); T=np.arange(len(V)).reshape(-1,3)
    return (I[cls],V,N/(np.linalg.norm(N,axis=1,keepdims=True)+1e-12),T)
def tube(cls,P,hw,hh,up=(0,1,0),caps=True):   # box section swept along points
    P=np.asarray(P,float); d=np.gradient(P,axis=0); d/=np.linalg.norm(d,axis=1,keepdims=True); s=np.cross(d,up); s/=np.linalg.norm(s,axis=1,keepdims=True); u=np.cross(s,d); hw=np.broadcast_to(hw,len(P))[:,None]; hh=np.broadcast_to(hh,len(P))[:,None]
    c=np.stack([P-s*hw-u*hh,P-s*hw*.9+u*hh*.6,P-s*hw*.5+u*hh,P+s*hw*.5+u*hh,P+s*hw*.9+u*hh*.6,P+s*hw-u*hh],1); n=len(P);k=6; V=c.reshape(-1,3); T=[]
    for i in range(n-1):
        for j in range(k): a,b=i*k+j,i*k+(j+1)%k; T+=[[a,b,a+k],[b,b+k,a+k]]
    for j in range(1,k-1): T+=[[0,j+1,j],[(n-1)*k,(n-1)*k+j,(n-1)*k+j+1]]
    V=np.array(V);T=np.array(T); vol=np.einsum('ij,ij->i',V[T[:,0]]-V.mean(0),np.cross(V[T[:,1]]-V.mean(0),V[T[:,2]]-V.mean(0))).sum()
    return part(cls,V,T if vol>0 else T[:,::-1])
def at(m,v,uv,x): e,d=ray(np.array([uv],float),cam(m,v)); return (e+d*((x-e[0])/d[:,0])[:,None])[0]
def extras(m,b,t,info):
    out=[]; f=lambda P:b.ev(np.asarray(P,float),t,ch=1000)
    def topy(x,z):
        y=np.linspace(1.0,1.75,151); P=np.stack([np.full(151,x),y,np.full(151,z)],1); F=f(P); k=np.where(F<0)[0]; return y[k[-1]]+.0025 if len(k) else 1.4
    # wheel wells: tunnel and inner wall, tucked just under the arch edge
    for z in info['hz']:
        R=info['Rw']-.002; bt=b.yc+.004; a=np.linspace(0,np.pi,25); arc=[(z-R,bt)]+[(z-R*np.cos(q),info['hy']+R*np.sin(q)) for q in a]+[(z+R,bt)]; arc=np.array(arc); xi=b.W-.34
        xs=[]
        for zz,yy in arc:
            x=np.linspace(xi,b.W+.05,300); F=f(np.stack([x,np.full(300,max(yy,b.yc+.01)),np.full(300,zz)],1)); k=np.where(F<0)[0]; xs.append(x[k[-1]]+.0105 if len(k) else xi+.05)
        n=len(arc); V=np.vstack([np.c_[xs,arc[:,1],arc[:,0]],np.c_[np.full(n,xi),arc[:,1],arc[:,0]]]); T=[]
        for i in range(n-1): T+=[[i,i+1,i+n],[i+1,i+1+n,i+n]]
        T=np.array(T); c=V[T].mean(1); nn=np.cross(V[T[:,1]]-V[T[:,0]],V[T[:,2]]-V[T[:,0]]); inward=(np.array([0,info['hy'],z])-c)[:,1:]; s=(nn[:,1:]*inward).sum()
        out.append(part('dpl',V,T if s>0 else T[:,::-1])); q=list(range(n)); W=V[n:]; T=np.array([[0,i,i+1] for i in range(1,n-1)]); nn=np.cross(W[T[:,1]]-W[T[:,0]],W[T[:,2]]-W[T[:,0]]); out.append(part('dpl',W,T if nn[:,0].sum()>0 else T[:,::-1]))
    # flat floor between the wells
    zz=np.linspace(-2.3,2.3,140); W2=[]
    for z in zz:
        inw=any(abs(z-h)<info['Rw'] for h in info['hz']); x=np.linspace(0,b.W+.03,200); F=f(np.stack([x,np.full(200,b.yc+.002),np.full(200,z)],1)); k=np.where(F<0)[0]; W2.append(min(x[k[-1]] if len(k) else -1,b.W-.34 if inw else 9))
    W2=np.array(W2); ok=W2>0; zz=zz[ok];W2=W2[ok]; n=len(zz); V=np.vstack([np.c_[np.zeros(n),np.full(n,b.yc+.002),zz],np.c_[W2,np.full(n,b.yc+.002),zz]]); T=np.array([q for i in range(n-1) for q in ([i,i+n,i+1],[i+1,i+n,i+1+n])]); nn=np.cross(V[T[:,1]]-V[T[:,0]],V[T[:,2]]-V[T[:,0]]); out.append(part('dpl',V,np.where((nn[:,1]<0)[:,None],T,T[:,::-1])))
    if m in RAIL:
        px,x,h=RAIL[m]; P=np.array([at(m,'side',p,x) for p in px]); # smooth
        from scipy.interpolate import PchipInterpolator as PI
        o=np.argsort(P[:,2]); P=P[o]; zz=np.linspace(P[0,2]+.01,P[-1,2]-.01,22); yy=PI(P[:,2],P[:,1])(zz); tp=np.array([topy(x,z) for z in zz]); yy=np.maximum(yy-h*.35,tp+.0); yy[0]=tp[0]; yy[-1]=tp[-1]
        yy[3:-3]=np.maximum(yy[3:-3],tp[3:-3]+.035); out.append(tube('pla',np.c_[np.full(22,x),yy,zz],.019,h*.42))
        for u in FEET[m]:
            z=at(m,'side',(u,320),x)[2]; y0=topy(x,z)-.01; y1=np.interp(z,zz,yy); y1=max(y1,y0+.02); out.append(tube('pla',[(x,y0,z),(x,y1,z)],.014,.05,up=(1,0,0)))
    if m in AERIAL:
        a,c=AERIAL[m]; A=at(m,'side',a,0);B2=at(m,'side',c,0); A[1]=topy(.001,A[2])-.004; out.append(tube('blk',[A,A+(B2-A)*.08],.013,.013)); out.append(tube('blk',[A+(B2-A)*.07,B2],.0035,.0035))
    if m in FIN:
        P=at(m,'side',FIN[m],0); y=topy(.001,P[2]); L=.17; V=[];
        prof=[(-L*.75,0),(-L*.2,.028),(L*.12,.062),(L*.3,.064),(L*.42,0)]
        for sx in (-1,1):
            for k,(dz,dy) in enumerate(prof): V.append((sx*(.028 if dy==0 else .012 if dy<.05 else .005),y+dy-(.004 if dy==0 else 0),P[2]+dz))
        T=[[0,2,1],[0,3,2],[0,4,3],[5,6,7],[5,7,8],[5,8,9]]+[q for i in range(4) for q in ([i,i+1,i+5],[i+1,i+6,i+5])]; V=np.array(V);T=np.array(T); ce=V.mean(0); nn=np.cross(V[T[:,1]]-V[T[:,0]],V[T[:,2]]-V[T[:,0]]); fl=(nn*(V[T].mean(1)-ce)).sum(1)<0; T[fl]=T[fl][:,::-1]; out.append(part('blk',V,T,False))
    def zsurf(x,y,s):      # front (s=-1) / rear (s=1) face depth at x,y
        zz=np.linspace(s*1.2,s*2.35,240); F=f(np.stack([np.full(240,abs(x)),np.full(240,y),zz],1)); k=np.where(F<0)[0]; i=k[-1] if len(k) else 100; i=min(i,238); return zz[i]+(zz[i+1]-zz[i])*F[i]/(F[i]-F[i+1]-1e-12)
    def yat(v,uv): # height on the centre line of a picture point
        s=-1 if v=='34' else 1; e0,d=ray(np.array([uv],float),cam(m,v)); return (e0+d[0]*(-e0[0]/d[0][0]))[1]
    whole=[]
    def stroke(cl,A,Bp,w,s,off,th=.004):
        n=max(2,int(np.hypot(Bp[0]-A[0],Bp[1]-A[1])/.05)+1); pts=[(A[0]+(Bp[0]-A[0])*q,A[1]+(Bp[1]-A[1])*q) for q in np.linspace(0,1,n)]; P=np.array([(x,y,zsurf(x,y,s)+s*off) for x,y in pts]); whole.append(tube(cl,P,w/2,th,up=(0,0,s)))
    for v,uv,h in BADGE[m]:
        s=-1 if v=='34' else 1; y=yat(v,uv); hw=h*.39
        for r_,w_ in ((1,.17),(.56,.13)):
            c=[(0,h/2*r_),(hw*r_,0),(0,-h/2*r_),(-hw*r_,0)]; z=max((zsurf(px,y+py,s)*s for px,py in c+[(0,0),(0,h/4),(0,-h/4),(hw/2,h/4),(hw/2,-h/4)])); o=np.array([(px,y+py) for px,py in c]); i=np.array([(px*(1-w_/r_*1.0),y+py*(1-w_/r_*1.0)) for px,py in c]); V=np.vstack([np.c_[o,np.full(4,s*(z+.013))],np.c_[i,np.full(4,s*(z+.021))],np.c_[i*[.92,1]+[0,0],np.full(4,s*(z+.011))]]); T=[]
            for j in range(4): k=(j+1)%4; T+=[[j,k,j+4],[k,k+4,j+4],[j+4,k+4,j+8],[k+4,k+8,j+8]]
            T=np.array(T) if s>0 else np.array(T); nn=np.cross(V[T[:,1]]-V[T[:,0]],V[T[:,2]]-V[T[:,0]]); T=np.where((nn[:,2]*s>0)[:,None],T,T[:,::-1]); whole.append(part('chr',V,T,False))
    FONT={'K':[(0,0,0,1),(0,.42,1,1),(.3,.6,1,0)],'W':[(0,1,.25,0),(.25,0,.5,.8),(.5,.8,.75,0),(.75,0,1,1)],'I':[(.5,0,.5,1)],'D':[(0,0,0,1),(0,1,.7,1),(.7,1,1,.7),(1,.7,1,.3),(1,.3,.7,0),(.7,0,0,0)],'G':[(1,1,.2,1),(.2,1,0,.8),(0,.8,0,.2),(0,.2,.2,0),(.2,0,1,0),(1,0,1,.5),(1,.5,.55,.5)],'E':[(0,0,0,1),(0,1,1,1),(0,.5,.85,.5),(0,0,1,0)],'R':[(0,0,0,1),(0,1,1,1),(1,1,1,.45),(1,.45,0,.45),(.5,.45,1,0)],'T':[(0,1,1,1),(.5,1,.5,0)],'B':[(0,0,0,1),(0,1,.9,1),(.9,1,.9,.5),(0,.5,1,.5),(1,.5,1,0),(1,0,0,0)],'U':[(0,1,0,.2),(0,.2,.2,0),(.2,0,.8,0),(.8,0,1,.2),(1,.2,1,1)],'S':[(1,1,0,1),(0,1,0,.5),(0,.5,1,.5),(1,.5,1,0),(1,0,0,0)]}
    def text(v,y,h,width,tx,cl,off,asp,wt):
        s=-1 if v=='34' else 1; n=len(tx); pitch=(width-h*asp)/(n-1); 
        for i,ch in enumerate(tx):
            for a,bq,c,d in FONT[ch]:
                X=lambda q:s*((-width/2+pitch*i)+q*h*asp); stroke(cl,(X(a),y+(bq-.5)*h),(X(c),y+(d-.5)*h),wt,s,off,.003)
    for v,uv,h,w_,tx,cl in TEXT[m]: text(v,yat(v,uv),h,w_,tx,cl,.004 if v!='34' else .010,1.25,h*.17)
    text('34',yat('34',PLATE[m]),.062,.042*len(m)+.05,m.upper(),'blk',.0155 if m!='Duster' else .0195,.5,.009)
    info['whole']=whole
    # door mirror: rounded housing, glass facing back, arm to the door
    u,v,_=MIRROR[m]; w=.20 if m!='Kwid' else .175; h=.145 if m!='Duster' else .17; x0=b.W-.005; C=at(m,'side',(u,v),x0+w*.45); nu,nv=18,11; V=[]
    for i in range(nv):
        ph=-np.pi/2+np.pi*i/(nv-1)
        for j in range(nu):
            q=2*np.pi*j/nu; sg=lambda a,e:np.sign(a)*abs(a)**e; X=sg(np.cos(ph),.55)*sg(np.cos(q),.6); Z=sg(np.cos(ph),.55)*sg(np.sin(q),.6); Y=sg(np.sin(ph),.75)
            zc=np.clip(Z,-1,.55); V.append((C[0]+X*w/2+(-.012*Y),C[1]+Y*h/2*(1-.12*X),C[2]+zc*.075*(1.25 if zc<0 else 1)-X*.018*-1))
    T=[]
    for i in range(nv-1):
        for j in range(nu): a=i*nu+j;c=i*nu+(j+1)%nu; T+=[[a,c+nu,c],[a,a+nu,c+nu]]
    V=np.array(V);T=np.array(T); ce=V.mean(0); nn=np.cross(V[T[:,1]]-V[T[:,0]],V[T[:,2]]-V[T[:,0]]); 
    if (nn*(V[T].mean(1)-ce)).sum()<0: T=T[:,::-1]
    out.append(part('blk',V,T)); g=[(C[0]+a*w*.40,C[1]+c*h*.36,C[2]+.075*.55+.004+a*.012) for a,c in ((-1,-.8),(-.8,-1),(.8,-1),(1,-.8),(1,.7),(.7,1),(-.8,1),(-1,.8))]
    G=np.array(g); T=np.array([[0,i,i+1] for i in range(1,7)]); nn=np.cross(G[T[:,1]]-G[T[:,0]],G[T[:,2]]-G[T[:,0]]); out.append(part('sil',G,T if nn[:,2].sum()>0 else T[:,::-1]))
    out.append(tube('blk',[(C[0]-w*.5-.09,C[1]-h*.42,C[2]-.03),(C[0]-w*.15,C[1]-h*.40,C[2]-.005)],.035,.022))
    return out
RIM={'Kwid':.68,'Kiger':.66,'Triber':.69,'Duster':.68}; WID={'Kwid':.165,'Kiger':.195,'Triber':.185,'Duster':.215}
def ang(a,r): return (r*np.cos(np.radians(a)),r*np.sin(np.radians(a)))
def star(P,n=5,ph=0): return [rotate(P,ph+360/n*i,origin=(0,0)) for i in range(n)]
def circ(r,q=40): return Polygon([ang(360/q*i,r) for i in range(q)])
def spokes(m,lod):     # flat shapes in rim units (rim radius = 1), spoke along +x : [(class, polygon, height, thickness)]
    q=40 if lod==0 else 12; ring=lambda a,b:circ(a,q).difference(circ(b,q)); o=[]
    if m=='Kwid':
        hole=Polygon([(.42,-.13),(.50,-.21),(.74,-.23),(.80,-.06),(.76,.17),(.62,.20),(.46,.10)]); disc=circ(1,q).difference(unary_union(star(hole,5,15))); o.append(('sil',disc,0,.03))
        if lod==0:
            cre=Polygon([(.30,.05),(.55,.16),(.95,.05),(.96,.16),(.55,.24),(.28,.12)]); o+=[('gry',s,.004,.004) for s in star(cre,5,45)]; o.append(('sil',circ(.14,20),.016,.016)); o+=[('gry',s,.012,.012) for s in star(Point(.25,0).buffer(.05,3),3,30)]
    elif m=='Kiger':
        o.append(('rimk',ring(1,.93),0,.02)); arm=Polygon([(0,-.20),(.5,-.15),(1,-.33),(1.0,.33),(.5,.15),(0,.20)]).intersection(circ(.98,q)); 
        tip=Polygon([(.50,-.165),(1.0,-.345),(1.0,.345),(.50,.165)]).intersection(circ(.99,q)); no=Polygon([(.72,-.10),(.92,-.16),(.92,.10),(.78,.09)])
        o.append(('rimk',unary_union(star(arm)+[circ(.32,20)]),-.006,.03)); 
        o+=[('sil',(s.difference(n) if lod==0 else s),.004,.02) for s,n in zip(star(tip),star(no))]
        if lod==0: o.append(('blk',circ(.13,20),.008,.01)); o.append(('sil',Polygon([(.09,0),(0,.05),(-.09,0),(0,-.05)]),.011,.004)); o+=[('gry',s,.0,.012) for s in star(Point(.23,0).buffer(.045,3),4)]
    elif m=='Triber':
        o.append(('sil',ring(1,.94),.002,.02)); bl=[Polygon([(.30,-.05),(.98,-.20),(.98,-.09),(.62,-.045)]),Polygon([(.30,.05),(.62,.045),(.98,.09),(.98,.20)])]
        arm=Polygon([(0,-.16),(.4,-.12),(.97,-.24),(.97,.24),(.4,.12),(0,.16)]); o.append(('rimk',unary_union(star(arm)+[circ(.30,20)]),-.006,.03)); 
        for p in bl: o+=[('sil',s,.004,.012) for s in star(p)]
        if lod==0: o.append(('blk',circ(.13,20),.006,.01)); o.append(('sil',Polygon([(.09,0),(0,.05),(-.09,0),(0,-.05)]),.009,.004)); o+=[('sil',s,.0,.012) for s in star(Point(.24,0).buffer(.045,3),4)]
    else:
        o.append(('rimg',ring(1,.93),0,.02)); arm=[Polygon([(.1,-.13),(.42,-.15),(.70,-.37),(.92,-.33),(.93,-.10),(.72,-.09),(.62,0),(.72,.09),(.93,.10),(.92,.33),(.70,.37),(.42,.15),(.1,.13)])]
        o.append(('rimg',unary_union([s for a in arm for s in star(a)]+[circ(.30,20)]),.002,.035))
        if lod==0: o.append(('blk',circ(.12,20),.006,.01)); o.append(('sil',Polygon([(.085,0),(0,.05),(-.085,0),(0,-.05)]),.009,.004)); o+=[('chr',s,.006,.012) for s in star(Point(.22,0).buffer(.04,3),5,36)]
    return o
def extr(cls,P,x,th,side,scale):
    out=[]
    for g in (P.geoms if hasattr(P,'geoms') else [P]):
        rings=[np.array(g.exterior.coords)[:-1]]+[np.array(i.coords)[:-1] for i in g.interiors]; V=np.vstack(rings); e=np.cumsum([len(r) for r in rings]).astype(np.uint32); T=ec.triangulate_float64(V,e).reshape(-1,3).astype(int)
        W=np.c_[np.full(len(V),x),V[:,1]*scale,V[:,0]*scale*-1]; nn=np.cross(W[T[:,1]]-W[T[:,0]],W[T[:,2]]-W[T[:,0]])[:,0]; T=np.where((nn>0)[:,None],T,T[:,::-1]); out.append(part(cls,W,T))
        if side:
            for r in rings:
                n=len(r); A=np.c_[np.full(n,x),r[:,1]*scale,-r[:,0]*scale]; Bk=A-[th,0,0]; X=np.vstack([A,Bk]); T=np.array([q for i in range(n) for q in ([i,(i+1)%n,i+n],[(i+1)%n,(i+1)%n+n,i+n])]); m2=(A+np.roll(A,-1,0))/2; nn=np.cross(X[T[0,1]]-X[T[0,0]],X[T[0,2]]-X[T[0,0]]); e2=.5*(A[0]+A[1])+nn/np.linalg.norm(nn)*.002
                ins=P.contains(Point(-e2[2]/scale,e2[1]/scale)); out.append(part(cls if cls!='sil' else 'gry',X,T if not ins else T[:,::-1],False))
    return out
def wheel(m,r,lod):
    w=WID[m];R=r*RIM[m]; hx=w/2; n=(56,14,8,6)[lod]
    pr=[(R*.97,hx-.012),(R*1.03,hx-.004),(R*1.12,hx+.002),(r-.035,hx),(r-.012,hx-.012),(r,hx-.030)] if lod==0 else [(R*1.0,hx-.004),(r-.02,hx),(r,hx-.028)] if lod==1 else [(R,hx),(r,hx-.012)]
    if lod==0: pr+=[(r,.045),(r-.006,.043),(r-.006,.037),(r,.035)]
    pr=pr+[(q,-x) for q,x in pr[::-1]]; V=[];T=[]
    for i in range(n):
        a=2*np.pi*i/n; V+=[(x,q*np.sin(a),q*np.cos(a)) for q,x in pr]
    k=len(pr)
    for i in range(n):
        for j in range(k-1): a=i*k+j;c=((i+1)%n)*k+j; T+=[[a,a+1,c],[a+1,c+1,c]]
    V=np.array(V);T=np.array(T); nn=np.cross(V[T[:,1]]-V[T[:,0]],V[T[:,2]]-V[T[:,0]]); cc=V[T].mean(1)*[0,1,1]
    if (nn*cc).sum()<0: T=T[:,::-1]
    out=[part('tyr',V,T)]; q=(40,12,8,6)[lod]; face=[]
    if lod<2:
        if lod==0: # barrel (seen from outside through the spokes) and brake disc
            a=np.linspace(0,2*np.pi,q+1)[:-1]; Vb=np.vstack([np.c_[np.full(q,hx-.012),R*.97*np.sin(a),R*.97*np.cos(a)],np.c_[np.full(q,.02),R*.93*np.sin(a),R*.93*np.cos(a)]]); Tb=np.array([z for i in range(q) for z in ([i,(i+1)%q,i+q],[(i+1)%q,(i+1)%q+q,i+q])]); nn=np.cross(Vb[Tb[:,1]]-Vb[Tb[:,0]],Vb[Tb[:,2]]-Vb[Tb[:,0]]); 
            if (nn[:,1:]*Vb[Tb].mean(1)[:,1:]).sum()>0: Tb=Tb[:,::-1]
            face.append(part('rimk',Vb,Tb)); face+=extr('dpl',circ(.95,q),.022,0,False,R); face+=extr('dsk',circ(.60,24),.032,.01,False,R)
        else: face+=extr('dpl',circ(1,q),hx-.022,0,False,R)
        for cl,P,h,th in spokes(m,lod):
            if lod and cl=='gry': continue
            face+=extr(cl,P.simplify(.03 if lod else .002),hx-.010+h,th,lod==0,R)
    else:
        face+=extr({'Kwid':'sil','Kiger':'rimk','Triber':'gry','Duster':'rimg'}[m],circ(1,q),hx-.004,0,False,R)
    out+=face+[(c,V*[-1,1,1],N*[-1,1,1],T[:,::-1]) for c,V,N,T in face]; return out
