import sys; sys.path.insert(0,'/home/claude/truprep')
import numpy as np, trimesh
import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from truprep.wza import WZA
from truprep.supports import extract_supports
w=WZA.read('ref/2026-12-15/Slices.WZA'); t=w.layer_thickness
S=extract_supports(w)
names={0:'12',1:'45'}
meshes={}
for pi in (0,1):
    m=trimesh.load(f'ref/2026-12-15/2026-12-14_00004-006-{names[pi]}-inlay_cad.stl'); m.apply_transform(np.load(f'/home/claude/M_{pi}.npy')); meshes[pi]=m
# contact analysis: normal of placed mesh at support tip
stats=[]
for s in S:
    m=meshes[s.part]; tip=np.array([*s.tip,(s.last_layer+1)*t])
    cp,dist,fid=m.nearest.on_surface([tip])
    nz=m.face_normals[fid[0]][2]
    stats.append((s.part,dist[0],nz,tip[2]))
st=np.array(stats)
print('supports',len(S),'tip-to-surface dist mean/max',st[:,1].mean().round(3),st[:,1].max().round(3))
print('normal z of touched faces: min/max',st[:,2].min().round(2),st[:,2].max().round(2),' (negative = face looks down to plate)')
fig=plt.figure(figsize=(11,7)); ax=fig.add_subplot(111,projection='3d')
for pi,m in meshes.items():
    tri=m.vertices[m.faces]
    pc=Poly3DCollection(tri,alpha=0.12,facecolor='#1240e0',edgecolor='none'); ax.add_collection3d(pc)
for s in S:
    c=np.array(s.centers); z=np.arange(s.first_layer,s.last_layer+1)*t
    ax.plot(c[:,0],c[:,1],z,color='#e2462f',lw=1.4)
    ax.scatter([c[-1,0]],[c[-1,1]],[z[-1]],color='#e2462f',s=8)
ax.set_xlim(-11,11); ax.set_ylim(-11,11); ax.set_zlim(0,23); ax.set_box_aspect((22,22,23))
ax.view_init(elev=14,azim=-60); ax.set_xlabel('X, мм'); ax.set_ylabel('Y, мм'); ax.set_zlabel('Z, мм')
ax.set_title('Платформа 15.12: вкладки из STL, поставленные по WZA, и 27 поддержек, восстановленных из слоёв')
plt.tight_layout(); plt.savefig('/home/claude/out/Platforma 15-12 podderzhki.png',dpi=120)
