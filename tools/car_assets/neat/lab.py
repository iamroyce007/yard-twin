# Step 1: paint / dual-tone roof / trim masks, from how the same picture changes between paints. Writes lab_*.npz.
import numpy as np, cv2, os
R=os.path.join(os.path.dirname(os.path.abspath(__file__)),'../../../data/3d/cars/reference/')
SOLID={'Kwid':['OD34','TEB76','TED18','TEK23','TERRD'],'Kiger':['OD34','OVC61','TED37','TEKAD','TERCA'],'Triber':['OD34','OVC61','TECNZ','TEKAD','TERRD'],'Duster':['OQX1','OVC61','TEB53','TEK23','TENBW']}
DUAL={'Kwid':['BIYXB','BIYWP','BIYXD'],'Kiger':['BIXNY','BIXYV','BIYZM'],'Triber':['BIXNY','BIYZL','BIYZK'],'Duster':['BIXCC','BIXEF','BIYWR','BIYZZ']}
def load(m,v,L): return np.stack([cv2.imread(R+f'{m}/paint_{c}_{v}.jpg').astype(np.float32) for c in L])
def clean(b,a=40):
    b=b.astype(np.uint8)
    for val in (1,0):
        n,l,s,_=cv2.connectedComponentsWithStats((b==val).astype(np.uint8),connectivity=4)
        for i in range(1,n):
            if s[i,4]<a: b[l==i]=1-val
    return b.astype(bool)
def spread(A):
    # relative spread: works on dark shaded paint too
    return (A.max(0)-A.min(0)).max(-1)/(A.max(0).max(-1)+25)
def masks(m,v):
    S=load(m,v,SOLID[m]); Du=load(m,v,DUAL[m])
    ps=clean(cv2.GaussianBlur(spread(S),(0,0),.7)>.36); pd=clean(cv2.GaussianBlur(spread(Du),(0,0),.7)>.36)
    dark=S.min(0).min(-1); chroma=(S.max(-1)-S.min(-1)).max(0)
    sil=clean((dark<247)|(chroma>25),400)
    return ps,pd,sil,np.median(S,0),np.median(Du,0)
if __name__=='__main__':
    from concurrent.futures import ProcessPoolExecutor as P
    J=[(m,v) for m in SOLID for v in ('side','34','rear34')]
    with P(4) as ex: O=list(ex.map(masks,*zip(*J)))
    for (m,v),(ps,pd,sil,ms,md) in zip(J,O): np.savez_compressed(f'lab_{m}_{v}.npz',ps=ps,pd=pd,sil=sil,ms=ms.astype(np.uint8),md=md.astype(np.uint8))
