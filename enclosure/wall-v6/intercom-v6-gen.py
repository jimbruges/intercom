import json,math
H=121.0;Dt=50.0;Db=73.3;zs=58.0;W=3.0;X=73.0;SX=68.9
tn=(Db-Dt)/(H-zs);th=math.atan(tn);sn,cs=math.sin(th),math.cos(th)
def yo(z): return -Db+(z-zs)*tn
r=lambda v:round(v,3)
C=[]
def add(c,**p): C.append({"command":c,"params":p})
def box(name,x0,x1,y0,y1,z0,z1,op,tg=None,body=None):
    p=dict(length=r(x1-x0),width=r(y1-y0),height=r(z1-z0),corner=[r(x0),r(y0),r(z0)],operation=op,name=name)
    if tg: p['targets']=tg
    if body: p['body_name']=body
    add('solid.box',**p)
def cyl(name,base,axis,rad,h,op,tg=None,body=None):
    p=dict(radius=rad,height=r(h),base=[r(v) for v in base],axis=[r(v) for v in axis],operation=op,name=name)
    if tg: p['targets']=tg
    if body: p['body_name']=body
    add('solid.cylinder',**p)
LR=lambda s:"LR"[s>0]
def V(a,b,k=1): return (a[0]+k*b[0],a[1]+k*b[1])
# ---- panel geometry in (y,z)
ts=(sn,cs); ns=(cs,-sn)          # slope tangent (up the slope), inward normal
u=(W-W*cs)/sn; Ifs=(-Db+W, zs-W*sn+u*cs)
u=(H-W-zs+W*sn)/cs; Ist=(-Db+W*cs+u*sn, H-W)
P={'PanelBottom':[(-Db,0),(-3,0),(-3,W),(-Db+W,W)],
   'PanelFront':[(-Db,0),(-Db+W,W),Ifs,(-Db,zs)],
   'PanelSlope':[(-Db,zs),Ifs,Ist,(-Dt,H)],
   'PanelTop':[(-Dt,H),Ist,(-3,H-W),(-3,H)]}
for nm,pts in P.items():
    add('sketch.create',plane='YZ',name=nm+'Profile')
    add('sketch.line',points=[[r(a),r(b)] for a,b in pts],closed=True); add('sketch.finish')
    add('solid.extrude',distance=2*X,direction='symmetric',name=nm+'Block',body_name=nm)
# panel frames: outer point fn(s) , tangent, inward normal
def slope_out(z): return (yo(z),z)
F={'PanelBottom':(lambda y:(y,0.0),(1,0),(0,1)),
   'PanelFront':(lambda z:(-Db,z),(0,1),(1,0)),
   'PanelSlope':(slope_out,ts,ns),
   'PanelTop':(lambda y:(y,H),(1,0),(0,-1))}
SCREWS={'PanelBottom':(-62,-12),'PanelFront':(30,53),'PanelSlope':(92,110),'PanelTop':(-40,-12)}
# ---- printer, power
pcx=-9.1; pcy=-35.9
bx0,bx1=pcx-55.5,pcx+55.5
box('PrinterOpening',bx0-0.2,bx1+0.2,-68.8,-2.9,-1,W+1,'cut',['PanelBottom'])
ux=56.0
box('UsbCOpening',ux-3.75,ux+3.75,-41.5,-28.5,-1,W+1,'cut',['PanelBottom'])
for i,y in enumerate((-43.5,-26.5)): cyl(f'UsbCScrew{i+1}',[ux,y,-1],[0,0,1],1.7,W+2,'cut',['PanelBottom'])
SO=[(-69,-48),(-69,-26),(49.5,-58),(49.5,-12)]
for i,(x,y) in enumerate(SO): cyl(f'FrameStandoff{i+1}',[x,y,W-0.1],[0,0,1],2.5,7-W+0.1,'join',['PanelBottom'])
for i,(x,y) in enumerate(SO): cyl(f'FramePilot{i+1}',[x,y,7.1],[0,0,-1],1.25,5.1,'cut',['PanelBottom'])
# ---- front panel: modulinos, qwiic slots, shelf rib
cols=(-47,0,47);rows=(16,43.5);k=1
for zr in rows:
    for xm in cols:
        for dx in (-16,16):
            for dz in (-8,8):
                cyl(f'ModPilot{k}',[xm+dx,-Db-1,zr+dz],[0,1,0],1.3,W+2,'cut',['PanelFront']);k+=1
k=1
for zr in rows:
    for xq in (-70.5,-23.5,23.5,70.5):
        add('solid.box',length=5,width=W+2,height=10,center=[xq,-Db+W/2,zr],operation='cut',targets=['PanelFront'],name=f'QwiicSlot{k}');k+=1
box('ShelfRib',-65,18,-Db+W-0.1,-Db+W+3,54.5,57.4,'join',['PanelFront'])
# ---- slope: grille over speaker (speaker moved left)
scx=-24.5
inner=lambda z: yo(z)+W/cs
zc=66.0;k=1
while zc<=101.1:
    box(f'Grille{k}',scx-36,scx+36,yo(zc+1.1)-1,inner(zc-1.1)+1.2,zc-1.1,zc+1.1,'cut',['PanelSlope']); zc+=5;k+=1
# ---- top: mic, label field with flush text, QR recess (flush modules added later)
mx,my=53.0,-26.0
box('MicOpening',mx-9.5,mx+9.5,my-5.25,my+5.25,H-W-1,H+1,'cut',['PanelTop'])
for i,x in enumerate((mx-12.5,mx+12.5)): cyl(f'MicScrew{i+1}',[x,my,H-W-1],[0,0,1],1.7,W+2,'cut',['PanelTop'])
box('LabelRecess',-64,-8,-45.5,-7.5,H-0.6,H+1,'cut',['PanelTop'])
box('QrRecess',-5,33,-45.5,-7.5,H-0.8,H+1,'cut',['PanelTop'])
# ---- cheeks
oy,oz=-Db-cs*1,zs+sn*1
zf=oz+((-Db-1)-oy)/tn
yt=oy+(H+1-oz)*tn
prof=[[0,-1],[-Db-1,-1],[-Db-1,r(zf)],[r(yt),H+1],[0,H+1]]
for s in (-1,1):
    add('sketch.create',plane={'origin':[s*(X+2),0,0],'x_dir':[0,1,0],'y_dir':[0,0,1]},name=f'Cheek{LR(s)}Profile')
    add('sketch.line',points=prof,closed=True); add('sketch.finish')
    add('solid.extrude',distance=4,direction='symmetric',name=f'Cheek{LR(s)}Block',body_name=f'Cheek{LR(s)}')
# panel lugs on cheeks
for s in (-1,1):
    add('sketch.create',plane={'origin':[s*69.5,0,0],'x_dir':[0,1,0],'y_dir':[0,0,1]},name=f'Lugs{LR(s)}Sketch')
    for nm,(fo,t,n) in F.items():
        for p in SCREWS[nm]:
            o=fo(p); c=V(o,n,W)
            q=[V(V(c,t,a),n,b) for a,b in ((-4,0),(4,0),(4,6),(-4,6))]
            add('sketch.line',points=[[r(a),r(b)] for a,b in q],closed=True)
    add('sketch.finish')
    add('solid.extrude',distance=7,direction='symmetric',name=f'Lugs{LR(s)}',operation='join',targets=[f'Cheek{LR(s)}'])
k=1
for s in (-1,1):
    for nm,(fo,t,n) in F.items():
        for p in SCREWS[nm]:
            o=fo(p); c=V(o,n,W-0.2)
            cyl(f'LugPilot{k}',[s*SX,c[0],c[1]],[0,n[0],n[1]],1.25,6.4,'cut',[f'Cheek{LR(s)}'])
            add('solid.hole',position=[r(s*SX),r(o[0]),r(o[1])],clearance='M3',head='ISO 10642',head_gap=0.2,targets=[nm],name=f'PanelScrew{k}')
            k+=1
# ---- back plate
box('BackPlateBlock',-X,X,-3,0,0,H,'new',body='BackPlate');BP=['BackPlate']
box('SpeakerShelf',-72.5,20.3,-68.9,-21,57.4,59.9,'join',BP)
box('ShelfArm',-72.5,2,-21.1,-2.9,57.4,59.9,'join',BP)
for s in (-1,1):
    x0=scx+s*42.3; box(f'SpkStop{LR(s)}',*sorted([x0,x0+s*2]),-50,-2.9,59.8,66,'join',BP)
for nm,x0,x1,z0,z1 in [('HubRibLowL',-65,3,67.2,70),('HubRibLowR',16,54,67.2,70),('HubRibTopL',-65,-39,97.9,100.7),('HubRibTopR',1,54,97.9,100.7)]:
    box(nm,x0,x1,-17,-2.9,z0,z1,'join',BP)
for zl in (30,100):
    for s in (-1,1):
        box(f'BackLug{zl}{LR(s)}',*sorted([s*66,s*X]),-7.3,-2.9,zl-4,zl+4,'join',BP)
for s in (-1,1):
    cyl(f'Keyhole{LR(s)}',[s*45,1,106],[0,-1,0],4.25,5,'cut',BP)
    box(f'Keyslot{LR(s)}',s*45-2.25,s*45+2.25,-4,1,106,116,'cut',BP)
k=1
for zl in (30,100):
    for s in (-1,1):
        cyl(f'BackLugPilot{k}',[s*(X+0.1),-5.1,zl],[-s,0,0],1.25,7.2,'cut',BP)
        add('solid.hole',position=[s*(X+4),-5.1,zl],clearance='M3',head='ISO 10642',head_gap=0.2,targets=[f'Cheek{LR(s)}'],name=f'CheekScrew{k}');k+=1
# UNO standoffs on right cheek
U=lambda bx,by:(-9-by,78.58-bx)
holes=[(13.97,2.54),(15.24,50.8),(66.04,7.62),(66.04,35.56)]
for i,(bx,by) in enumerate(holes):
    y,z=U(bx,by); cyl(f'UnoStandoff{i+1}',[X+0.2,y,z],[-1,0,0],3,5.2,'join',['CheekR'])
for i,(bx,by) in enumerate(holes):
    y,z=U(bx,by); cyl(f'UnoPilot{i+1}',[68-0.1,y,z],[1,0,0],1.25,7,'cut',['CheekR'])
# ---- printer clamp frame (printer clips snap behind it)
box('FramePlate',-72.5,51.8,-69.5,-3.5,7,9,'new',body='PrinterFrame')
box('FrameHole',pcx-52.2,pcx+52.2,-65.1,-6.0,6,10,'cut',['PrinterFrame'])
for y in (-62,-12): box(f'FrameNotch{y}',-74,-65.5,y-4.3,y+4.3,6,10,'cut',['PrinterFrame'])
for i,(x,y) in enumerate(SO): cyl(f'FrameHole{i+1}',[x,y,6],[0,0,1],1.7,4,'cut',['PrinterFrame'])
json.dump({'commands':C},open('shell.json','w'))
# ---- text + QR (separate batch)
C=[]
zt=H-0.6
add('sketch.create',plane={'origin':[0,0,zt],'x_dir':[1,0,0],'y_dir':[0,1,0]},name='LabelSketch')
add('sketch.text',text='INTERCOM',at=[-60.5,-18.5],height=7,font='Arial',bold=True,letter_spacing=0.6)
for i,t in enumerate(['1  SCAN CODE, JOIN WI-FI','2  HOLD A BUTTON, SPEAK','3  LET GO TO PRINT']):
    add('sketch.text',text=t,at=[-60.5,-27.5-5.5*i],height=2.6)
add('sketch.finish')
add('solid.extrude',distance=0.6,name='LabelEmboss',operation='join',targets=['PanelTop'])
q=json.load(open('/Users/jimbruges/code/unoq-reminder/enclosure/wall-v6/qr_emboss.json'))
add('sketch.create',plane={'origin':[0,0,q['floor_z']],'x_dir':[1,0,0],'y_dir':[0,1,0]},name='QrSketch')
for x0,y0,x1,y1 in q['rects_xyxy']:
    add('sketch.line',points=[[x0,y0],[x1,y0],[x1,y1],[x0,y1]],closed=True)
add('sketch.finish')
add('solid.extrude',distance=0.8,name='QrEmboss',operation='join',targets=['PanelTop'])
json.dump({'commands':C},open('label.json','w'))
# ---- refs
C=[]
box('PrinterBezel',bx0,bx1,-68.4,-3.4,0,7,'new',body='RefPrinter')
box('PrinterBody',pcx-51.5,pcx+51.5,-64.4,-7.4,7,57,'join',['RefPrinter'])
box('UsbCFlange',ux-3.25,ux+3.25,-46.75,-23.25,W,W+6,'new',body='RefUsbCPanel')
box('UsbCBody',ux-3.35,ux+3.35,-41.5,-28.5,W+5.9,W+31,'join',['RefUsbCPanel'])
yf=inner(103)+0.5
box('SpkCore',scx-20.5,scx+20.5,yf,yf+32,60,103,'new',body='RefSpeaker')
for s in (-1,1): cyl(f'SpkEnd{LR(s)}',[scx+s*20.5,yf,81.5],[0,1,0],21.5,32,'join',['RefSpeaker'])
# hub flipped: tether end at x=54 (right), ports measured from it
box('HubBody',-65,54,-18.9,-3.1,70.05,97.8,'new',body='RefHub')
box('HubPdPlugRA',4,15,-15,-7,58.3,70.1,'join',['RefHub'])
box('HubB2PlugRA',-16,-1,-17,-5,97.7,117,'join',['RefHub'])
box('HubB3PlugRA',-37,-22,-17,-5,97.7,117,'join',['RefHub'])
box('HubTether',54,60,-14,-8,81,87,'join',['RefHub'])
box('MicFlange',mx-19,mx+19,my-6,my+6,H,H+5,'new',body='RefMicSocket')
box('MicSocketBody',mx-9,mx+9,my-5,my+5,H-37,H+0.1,'join',['RefMicSocket'])
cyl('GooseneckStub',[mx,my,H+5],[0,0,1],6,60,'new',body='RefGooseneck')
k=1
for zr in rows:
    for xm in cols:
        add('solid.box',length=41,width=1.6,height=25.36,center=[xm,-74.1,zr],operation='new',body_name=f'RefButtons{k}',name=f'Btn{k}Board')
        add('solid.box',length=30,width=5,height=8,center=[xm,-77.4,zr],operation='join',targets=[f'RefButtons{k}'],name=f'Btn{k}Caps');k+=1
def ub(name,bx0_,bx1_,by0,by1,x0,x1,op='join'):
    (ya,za),(yb,zb)=U(bx0_,by0),U(bx1_,by1)
    box(name,x0,x1,min(ya,yb),max(ya,yb),min(za,zb),max(za,zb),op,None if op=='new' else ['RefUnoQ'],'RefUnoQ' if op=='new' else None)
ub('UnoBoard',0,68.58,0,53.34,66.4,68,'new')
ub('UnoHeaderA',26.4,65,1.27,3.81,55.35,66.4)
ub('UnoHeaderD',17,65,49.53,52.07,55.35,66.4)
ub('UnoTopParts',8,62,6,47,63.85,66.4)
ub("UnoUnder",4,62,6,47,68,71)
ub('UnoUsbPlugRA',-12,0.5,33.84,41.84,58.4,66.4)
ub('UnoQwiicPlug',68,74.6,11.2,18.2,62.85,66.4)
json.dump({'commands':C},open('refs.json','w'))
print('Ifs',Ifs,'Ist',Ist,'prof',prof,'yf',yf)
