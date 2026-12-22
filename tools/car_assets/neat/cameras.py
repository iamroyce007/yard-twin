# Step 2: solve the three picture cameras from wheel hubs, tyre contacts and points seen in several views (1.1 px RMS).
import numpy as np, json
from scipy.optimize import least_squares
from camfit_data import *
# points where the near tyres touch the ground
BOT=[('34','Kiger',1,-1,721,716),('34','Kiger',1,1,336,643),('34','Triber',1,-1,748,722),('34','Triber',1,1,337,643),('34','Duster',1,-1,742,724),('34','Duster',1,1,325,644),('34','Duster',-1,-1,985,672),
('34','Kwid',1,-1,678,761),('34','Kwid',1,1,223,662),
('rear34','Kiger',-1,1,298,671),('rear34','Kiger',1,1,548,720),('rear34','Kiger',1,-1,945,646),('rear34','Triber',-1,1,305,670),('rear34','Triber',1,1,541,721),('rear34','Triber',1,-1,951,643),
('rear34','Duster',-1,1,297,673),('rear34','Duster',1,1,533,722),('rear34','Duster',1,-1,957,644),('rear34','Kwid',-1,1,283,726),('rear34','Kwid',1,1,565,795),('rear34','Kwid',1,-1,1040,687)]
def proj(P,c):
    az,el,dist,f,ox,oy=c[:6]
    d=np.array([np.sin(az)*np.cos(el),np.sin(el),-np.cos(az)*np.cos(el)]); fw=-d; rt=np.cross(fw,[0,1,0]); rt/=np.linalg.norm(rt); up=np.cross(rt,fw); eye=np.array([0,.8,0])+d*dist+rt*ox+up*oy
    q=np.atleast_2d(P)-eye; z=q@fw
    return np.stack([640+f*(q@rt)/z,480-f*(q@up)/z],1)
# tracks: model: [(name, side, front34, rear34)]
T={'Kiger':[('winF',(833,424),(651,431),None),('seamB',(591,612),(474,597),(747,603)),('seamT',(581,426),(497,422),(729,423)),('winR',(434,414),(395,411),(602,417)),
('hF',(641,468),(502,462),(777,462)),('hR',(387,450),(354,441),(605,456)),('vent',(857,474),(645,479),(907,463)),('trF',(781,610),(601,616),(859,593)),('trR',(447,574),(385,553),(644,578)),
('tail',(259,428),None,(492,437)),('head',(1024,472),(789,486),None),('fuel',(306,457),(311,444),(541,466))],
'Kwid':[('winF',(865,448),(579,420),None),('seamT',(561,438),(369,403),(798,430)),('winR',(310,399),(254,367),(591,393)),('hF',(617,498),(395,462),(845,489)),('hR',(353,484),(247,442),(660,487)),
('trR',(411,599),(281,547),(705,609)),('trF',(835,622),(537,603),(971,595)),('tail',(219,442),None,(537,450)),('head',(1087,491),(755,477),None),('mk',(1001,528),(661,513),(1059,499)),('fuel',(253,478),(202,435),(577,485))],
'Triber':[('winF',(871,434),(678,433),None),('seamT',(623,439),(500,431),(757,434)),('seamB',(630,614),(500,604),(772,613)),('winR',(276,383),(322,383),(477,379)),('notch',(441,419),(401,413),(625,423)),
('hF',(673,470),(520,469),(802,466)),('hR',(414,446),(370,437),(623,451)),('trF',(843,614),(640,626),(895,591)),('trR',(448,576),(384,557),(651,586)),('tail',(258,432),None,(489,439)),('head',(1021,476),(790,491),None),('fuel',(326,464),(324,451),(553,473))],
'Duster':[('winF',(838,410),(637,413),None),('seamT',(591,412),(472,411),(741,414)),('seamB',(596,581),(469,568),(758,574)),('winR',(293,362),(329,363),(496,358)),('hF',(635,455),(491,454),(782,453)),
('vF',(857,460),(642,465),(914,451)),('vR',(784,460),(591,461),(870,450)),('tail',(224,439),None,(466,450)),('head',(1061,458),(819,473),None),('fuel',(295,449),(304,438),(535,458))]}
tr=[(m,n,o) for m in M for n,*o in T[m]]
NC=27
def cam(p,v,m):
    i=V.index(v); c=p[i*8:i*8+8]     # az el dist ox oy | kwid dist ox oy
    return np.array([c[0],c[1],c[5],p[24]*1000,c[6],c[7]]) if m=='Kwid' else np.array([c[0],c[1],c[2],p[24]*1000,c[3],c[4]])
def res(p,w=True):
    zo=p[27:31];hx=p[31:35];r=p[35:39]; X=p[39:].reshape(-1,3); o=[]
    for v in V:
        for i,m in enumerate(M):
            wb=D[m][3]; o+=list((proj([[hx[i],r[i],zo[i]+wb/2],[hx[i],r[i],zo[i]-wb/2]],cam(p,v,m))-np.array(H[v][m])).ravel())
            if v=='side': o.append(proj([[hx[i]-.05,0,zo[i]+wb/2]],cam(p,v,m))[0,1]-R[m][0])
    for v,m,sx,sz,u,w_ in BOT:
        i=M.index(m); q=proj([[sx*(hx[i]-.09),0.0,zo[i]+sz*D[m][3]/2]],cam(p,v,m))[0]; o+=[(q[0]-u)*.3,q[1]-w_]
    n0=len(o)
    for (m,n,ob),x in zip(tr,X):
        for v,b in zip(V,ob):
            if b: o+=list(proj([x],cam(p,v,m))[0]-np.array(b))
    n=len(o)
    o=list(np.arctan(np.array(o)/4)*4)
    o+=list((hx-(np.array([D[m][1]/2 for m in M])-.02))*60)
    o+=[np.degrees(p[i*8]-np.radians(a))*3 for i,a in enumerate((90,45,135))]+[np.degrees(p[i*8+1]-p[1])*1 for i in (1,2)]+list(zo*5)
    o+=[(p[i*8+2]-p[2])*3 for i in (1,2)]+[(p[i*8+5]-p[5])*3 for i in (1,2)]
    return np.array(o) if w else (np.array(o),n0,n)
p0=[]
for a in (90,45,135): p0+=[np.radians(a),.065,7.8,0,0,6.3,0,0]
p0+=[1.736,0,0]+[0]*4+[.85]*4+[.33]*4
for m,n,ob in tr: p0+=[.8,.8,(ob[0][0]-640)/-240.]
s=least_squares(res,p0,x_scale=np.maximum(np.abs(p0),.1),max_nfev=400); p=s.x
if __name__=='__main__':
    for i,v in enumerate(V): c=p[i*8:i*8+8]; print(v,'az %.2f el %.2f'%tuple(np.degrees(c[:2])),c[2:].round(2))
    print('f',p[24],'zo',p[27:31].round(3),'hx',p[31:35].round(3),'r',p[35:39].round(3)); a,n0,n=res(p,False); print('rms',np.sqrt((a[:n]**2).mean()),np.abs(a[:n0]).max(),np.abs(a[n0:n]).max())
    X=p[39:].reshape(-1,3)
    for (m,nn,ob),x in zip(tr,X):
        e=[np.abs(proj([x],cam(p,v,m))[0]-np.array(b)).max().round(1) for v,b in zip(V,ob) if b]; print(m,nn,x.round(3),e)
    json.dump({m:dict(cams={v:cam(p,v,m).tolist() for v in V},zo=p[27+i],hx=p[31+i],r=p[35+i],pts={nn:x.tolist() for (mm,nn,ob),x in zip(tr,X) if mm==m}) for i,m in enumerate(M)},open(__import__('os').path.join(__import__('os').path.dirname(__file__),'fit/cams.json'),'w'),indent=1)
