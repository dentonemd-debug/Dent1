import trimesh, numpy as np, sys
def tissue_is_bottom(m, axes_xy, step=0.2):
    z0,z1=m.bounds[:,2]; prof={i:[] for i in range(len(axes_xy))}
    for z in np.arange(z0+0.2,z1-0.2,step):
        s=m.section(plane_origin=[0,0,z],plane_normal=[0,0,1])
        if s is None: continue
        for e in s.discrete:
            c=e[:,:2].mean(0); r=np.linalg.norm(e[:,:2]-c,axis=1)
            if not (0.5<r.mean()<2.8 and r.std()<0.15*r.mean()): continue
            for i,f in enumerate(axes_xy):
                if np.linalg.norm(f(z)-c)<1.0: prof[i].append((z,r.mean()))
    votes=[]
    for i,p in prof.items():
        p=np.array(p)
        if len(p)<10: continue
        zz=p[:,0]; t=(zz-zz.min())/np.ptp(zz); r=p[:,1]
        lo,hi=r[t<0.35].std(),r[t>0.65].std()
        votes.append(np.sign(lo-hi)); print('   ch',i,'std low %.3f high %.3f'%(lo,hi))
    return np.sum(votes)>0, votes
if False:
    for D,fr in [('/home/claude/in','/home/claude/out4/frame.npy'),('/home/claude/in2','/home/claude/out_c2/frame.npy')]:
        m=trimesh.load(D+'/wax.stl'); m.apply_transform(np.load(fr))
        sys.path.insert(0,'/home/claude/tool')
        # get axes via simple hole detection
        pts=[]
        for z in np.arange(m.bounds[0,2]+0.3,m.bounds[1,2]-0.3,0.25):
            s=m.section(plane_origin=[0,0,z],plane_normal=[0,0,1])
            for e in (s.discrete if s is not None else []):
                c=e[:,:2].mean(0); r=np.linalg.norm(e[:,:2]-c,axis=1)
                if 0.9<r.mean()<1.5 and r.std()<0.1: pts.append([c[0],c[1],z])
        pts=np.array(pts); lab=-np.ones(len(pts),int); k=0
        for i in range(len(pts)):
            if lab[i]<0: lab[(np.linalg.norm(pts[:,:2]-pts[i,:2],axis=1)<2.5)&(lab<0)]=k; k+=1
        fs=[]
        for j in range(k):
            P=pts[lab==j]
            if len(P)<6: continue
            A=np.c_[P[:,2],np.ones(len(P))]; cx=np.linalg.lstsq(A,P[:,0],rcond=None)[0]; cy=np.linalg.lstsq(A,P[:,1],rcond=None)[0]
            fs.append(lambda z,cx=cx,cy=cy: np.array([cx[0]*z+cx[1],cy[0]*z+cy[1]]))
        print(D,'channels',len(fs)); print('  tissue at bottom?',tissue_is_bottom(m,fs))
