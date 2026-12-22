# Step 6: write raw_*.bin for build.mjs, and score the outline against the pictures. python3 export.py Kiger ; python3 export.py Kiger lo
import sys,struct,subprocess,time
from extras import *
def pack(parts):
    V=np.vstack([p[1] for p in parts]);N=np.vstack([p[2] for p in parts]);C=np.concatenate([np.full(len(p[1]),p[0]) for p in parts]); o=0;T=[]
    for p in parts: T.append(p[3]+o); o+=len(p[1])
    return V,N,C,np.vstack(T)
def dump(path,V,N,C,T):
    with open(path,'wb') as f: f.write(struct.pack('<II',len(V),len(T))); f.write(V.astype('<f4').tobytes()); f.write(N.astype('<f4').tobytes()); f.write(C.astype('<f4').tobytes()); f.write(T.astype('<u4').tobytes())
if __name__=='__main__':
    m=sys.argv[1]; t0=time.time(); lo=len(sys.argv)>2; b,t,M,info=bake(m,.03,False,.02) if lo else bake(m); parts=finish(M,not lo); ex=extras(m,b,t,info)
    # sides facing: fix
    V,N,C,T=pack(parts); zc=0; dump(f'raw_{m}_{"lo" if lo else "body"}.bin',V,N,C,T)
    if lo: print(m,'lo',len(T),round(time.time()-t0,1)); sys.exit()
    wh=info.pop('whole'); dump(f'raw_{m}_wh.bin',*pack(wh)); V,N,C,T=pack(ex); dump(f'raw_{m}_ex.bin',V,N,C,T)
    for l in range(4): dump(f'raw_{m}_w{l}.bin',*pack(wheel(m,info['r'],l)))
    json.dump(dict(info,classes=[[k]+([list(CLS[k])] if k in CLS else []) for k in ID]),open(f'raw_{m}.json','w'))
    w0=wheel(m,info['r'],0); W=[]
    for z in info['hz']:
        for s in (1,-1): W+=[(c,V*[1,1,1]+[s*(b.W-WID[m]/2-.022),info['hy'],z],N,T) for c,V,N,T in w0]
    al=mirror(parts+ex)+wh+W; print(m,sum(len(p[3]) for p in al),'wheel tris',[sum(len(p[3]) for p in wheel(m,info['r'],l)) for l in range(4)],round(time.time()-t0,1))
    from fit import data,UND,IGN; D=data(m); sc={}
    for v in ('side','34','rear34'):
        im=np.zeros((960,1280),np.uint8); C=cam(m,v)
        for cl,V,N,T in al:
            for q in (proj(V,C)[T]*16).round().astype(np.int32): cv2.fillConvexPoly(im,q,1,shift=4)
        U=np.array(UND[m][v]); yy=np.interp(np.arange(1280),U[:,0],U[:,1]); reg=np.arange(960)[:,None]<yy; 
        if v=='side': reg=(np.arange(960)[:,None]<600)&(np.ones((1,1280))>0)
        if m in AERIAL: a,c=AERIAL[m]; reg[:300]=False
        A=(im>0)&reg;B=D[v]['fill']&reg; sc[v]=round(float((A&B).sum()/(A|B).sum()),4)
    print(m,'IoU',sc); json.dump(sc,open(f'iou_{m}.json','w'))
