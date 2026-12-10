# INTERCOM v7 table stand: four round yellow nub feet and a curved paper slide.
# - Nubs: straight d16 cylinders with a domed end; each prints standing on its top, no supports. The back
#   pair have a 1 mm notch on the outer top edge that tucks under the cheek's bottom lip. They bolt on through the 4 existing bottom-panel screw holes
#   (M3 countersunk screws, 22-25 mm, from below; the head seats 19 mm up so a 20 mm shank reaches).
# - Slide: a 3 mm curved sheet (back side only) that turns the paper 90 degrees out of the front over a
#   serrated tear edge. Its two ears are clamped between the front nubs and the case, so it joins them.
#   Prints face down, no supports.
# The area under the printer's paper door stays open; the underside stands 36 mm off the table so a
# straight USB-C plug fits.
import json, math
A='/private/var/folders/1m/xl9j3tqn1wgblzhtvy1gqclm0000gn/T/solidcraft-mcp-42581-3a326830/v7/'
C=[]
R6=lambda v:round(v,6)
def add(c,**p): C.append({"command":c,"params":p})
def box(name,x0,x1,y0,y1,z0,z1,op,tg=None,body=None):
    p=dict(length=R6(x1-x0),width=R6(y1-y0),height=R6(z1-z0),corner=[R6(x0),R6(y0),R6(z0)],operation=op,name=name)
    if tg: p['targets']=[tg]
    if body: p['body_name']=body
    add('solid.box',**p)
ZT=-36.0                      # table: 36 mm under the bottom panel (35 mm for a straight USB-C plug + 1)
YF=-74.3                      # front face, flush with the cheeks
PCX=-9.1                      # paper centre = printer centre
PR_SLOT=15.0                  # paper slot, back from the bezel's front edge (-68.4): MEASURE YOURS
YS=R6(-68.4+PR_SLOT)          # paper slot y (paper drops straight down here)
HINGE_Y=-10.0                 # assumed paper-door hinge (door swings down about it): MEASURE YOURS
SX=68.9                       # existing screw x
SCREWS={'F':-62.0,'B':-12.0}
EAR=2.0                       # slide ear thickness (front nubs are this much shorter)
NR,RF=8.0,3.0                 # nub radius (reaches the cheek line), domed-end radius
DRIVER=20.0                   # longest screwdriver shank
ZS=ZT+DRIVER-1.0              # countersunk seat: head 19 mm up from the nub's end (z -17)
HEAD_R=3.4                    # M3 countersunk head (d 6) clearance bore below the seat
# ---- nubs: revolved half-profile (r,z) round the screw axis
for part,y in SCREWS.items():
    for s in (-1,1):
        zt=-EAR if part=='F' else 0.0
        nm=f'Nub{part}{"LR"[s>0]}'
        zcs=R6(ZS+(HEAD_R-1.7))                   # top of the 90-degree countersink
        add('sketch.create',plane={'origin':[s*SX,y,0],'x_dir':[1,0,0],'y_dir':[0,0,1]},name=nm+'Profile')
        add('sketch.line',points=[[1.7,zcs],[1.7,zt],[NR,zt],[NR,ZT+RF]])
        add('sketch.arc.center_point',center=[NR-RF,ZT+RF],start=[NR,ZT+RF],end=[NR-RF,ZT],clockwise=True)
        add('sketch.line',points=[[NR-RF,ZT],[HEAD_R,ZT],[HEAD_R,ZS],[1.7,zcs]])
        add('sketch.finish')
        add('solid.revolve',axis={'origin':[s*SX,y,0],'dir':[0,0,1]},operation='new',body_name=nm,name=nm)
        if part=='B':   # 1 mm notch on the outer top edge, tucked under the cheek's bottom lip
            x0,x1=sorted((s*72.95,s*78)); box(nm+'CheekNotch',x0,x1,y-9,y+9,-1,0.5,'cut',nm)
# ---- slide: end plates + ears that clamp under the front nubs
PX=58.4                       # end plates at |x| PX-2..PX (clear of the nubs at |x| >= 60.9)
for s in (-1,1):
    x0,x1=sorted((s*(PX-2),s*PX)); e0,e1=sorted((s*(PX-2),s*72.9))
    first=(s<0)
    box(f'SlidePlate{"LR"[s>0]}',x0,x1,YF,-57.0,-24.5,0,'new' if first else 'join',None if first else 'Slide','Slide' if first else None)
    box(f'SlideEar{"LR"[s>0]}',e0,e1,YF,-53.5,-EAR,0,'join','Slide')                # covers the whole nub top
    k0,k1=sorted((s*72.9,s*76.9)); box(f'SlideEarSkirt{"LR"[s>0]}',k0,k1,YF,-53.5,-EAR,-1,'join','Slide')  # fills under the cheek lip
    box(f'SlideLip{"LR"[s>0]}',e0,e1,YF,-73.4,0,3,'join','Slide')             # hooks the front-bottom edge
    add('solid.cylinder',radius=1.7,height=EAR+1,base=[s*SX,SCREWS['F'],-EAR-0.5],axis=[0,0,1],operation='cut',targets=['Slide'],name=f'SlideEarHole{"LR"[s>0]}')
T=3.0; Ro=12.0; zh=-18.0
cy=R6(YS-Ro*math.cos(math.pi/4)); zc=R6(zh+Ro*math.sin(math.pi/4))
zfl=R6(zc-math.hypot(YS-cy,zh-zc))
Rb=R6(math.hypot(YS-cy,zh-zc)+T)
pb=[R6(cy+Rb*math.cos(math.pi/4)),R6(zc-Rb*math.sin(math.pi/4))]
GL=R6(2*(PX-1))
add('sketch.create',plane={'origin':[0,0,0],'x_dir':[0,1,0],'y_dir':[0,0,1]},name='SlideProfile')
add('sketch.line',points=[[R6(YS+1.5),R6(zh+1.5)],[YS,zh]])
add('sketch.arc.center_point',center=[cy,zc],start=[YS,zh],end=[cy,zfl],clockwise=True)
add('sketch.line',points=[[cy,zfl],[YF,zfl],[YF,R6(zc-Rb)],[cy,R6(zc-Rb)]])
add('sketch.arc.center_point',center=[cy,zc],start=[cy,R6(zc-Rb)],end=pb)
add('sketch.line',points=[pb,[R6(pb[0]+1.5),R6(pb[1]+1.5)],[R6(YS+1.5),R6(zh+1.5)]])
add('sketch.finish')
add('solid.extrude',distance=GL,direction='symmetric',operation='join',targets=['Slide'],name='SlideSheet')
# ---- serrated tear edge: notches down into the slide's front edge (tear by pulling the paper down)
P=2.0; x0=PCX-32; n=32
pts=[[R6(x0),R6(zfl+0.1)]]
for i in range(n): pts+=[[R6(x0+i*P),zfl],[R6(x0+i*P+P/2),R6(zfl-1.5)]]
pts+=[[R6(x0+n*P),zfl],[R6(x0+n*P),R6(zfl+0.1)]]
add('sketch.create',plane={'origin':[0,YF,0],'x_dir':[1,0,0],'y_dir':[0,0,1]},name='TearTeeth')
add('sketch.line',points=pts,closed=True); add('sketch.finish')
add('solid.extrude',distance=3.0,direction='symmetric',operation='cut',targets=['Slide'],name='TearNotches')
json.dump({'commands':C},open(A+'stand.json','w'))
print('exit floor',zfl,'slide back corner',pb,'door r',-(YS-HINGE_Y))
