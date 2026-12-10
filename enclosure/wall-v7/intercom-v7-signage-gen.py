# INTERCOM v7 signage, humdrum style: a 0.6 mm sunken field with the letters rising flush to the panel's outer
# face (the QR field is 0.8 mm), so a marker run over the surface colours only the letters. Every panel prints
# outer face down. Also reshapes the front panel's Qwiic cable slots.
#   PanelSlope:  INTERCOM above the speaker grille, left-aligned with it; instructions centred in the space to
#                its right, with press icons: short dash = press, long dash = long press, 3 short = triple press
#   PanelTop:    Wi-Fi QR code + SCAN / FOR / SETUP stacked beside it; MIC in front of the mic socket
#   PanelBottom: PWR beside the USB-C socket
#   PanelFront:  Qwiic slots at x -70.5 (both rows) and x 70.5 (top row) removed; the rest made lozenges
# Text heights are cap heights (sketch.text height = cap height); widths below were measured in SolidCraft.
import json, math
A='/private/var/folders/1m/xl9j3tqn1wgblzhtvy1gqclm0000gn/T/solidcraft-mcp-42581-3a326830/v7/'
H,Dt,Db,zs,W=121.0,50.0,73.3,58.0,3.0
th=math.atan((Db-Dt)/(H-zs)); sn,cs=math.sin(th),math.cos(th)
D=0.6
C=[]
r=lambda v:round(v,4)
def add(c,**p): C.append({"command":c,"params":p})
def box(name,x0,x1,y0,y1,z0,z1,op,tg):
    add('solid.box',length=r(x1-x0),width=r(y1-y0),height=r(z1-z0),corner=[r(x0),r(y0),r(z0)],operation=op,targets=[tg],name=name)
def rect(u0,v0,u1,v1): add('sketch.line',points=[[r(u0),r(v0)],[r(u1),r(v0)],[r(u1),r(v1)],[r(u0),r(v1)]],closed=True)
TXT=dict(font='Arial',bold=True)
# ---- slope (u = x, v = up the slope from its front edge at z 58; outward normal n)
n=(0,-cs,sn)
def slope_plane(depth): return {'origin':[0,-Db-depth*n[1],zs-depth*n[2]],'x_dir':[1,0,0],'y_dir':[0,sn,cs]}
GX0,GX1=-60.5,11.5                       # speaker grille slots (x)
GV0,GV1=(64.9-zs)/cs,(102.1-zs)/cs       # grille slots (v): 7.36 .. 47.0
# INTERCOM: as wide as the grille (9.34 mm caps), left edge on the grille's left edge (I's side bearing is 0.0955 h), field as wide as the grille
HI=(GX1-GX0-7*0.6)/7.256; vI=GV1+4.0          # 7.256 mm of glyph per mm of cap height (measured)
FI=(GX0-2,vI-2,GX1+2,vI+HI+2)
# instructions: block centred on the grille's height and in the space between the grille and the corner screws
HT,PITCH=3.2,6.5
vb0=(GV0+GV1)/2+(3*PITCH-HT)/2           # SPEAK FOR NOTE baseline: block (v0-3*PITCH .. v0+HT) centred
u0=(GX1+65.8)/2-39.36/2-0.16             # SPEAK FOR NOTE is 39.36 mm wide
FT=(u0-1.8,vb0-3*PITCH-2,u0+39.5+2,vb0+HT+2)
add('sketch.create',plane=slope_plane(0),name='SlopeFieldSketch')
rect(*FI); rect(*FT)
add('sketch.finish'); add('solid.extrude',distance=2*D,direction='symmetric',operation='cut',targets=['PanelSlope'],name='SlopeField')
add('sketch.create',plane=slope_plane(D),name='SlopeSignSketch')
add('sketch.text',text='INTERCOM',at=[r(GX0-0.0955*HI),r(vI)],height=HI,letter_spacing=0.6,**TXT)
add('sketch.text',text='SPEAK FOR NOTE',at=[r(u0),r(vb0)],height=HT,**TXT)
rows=[('PLAY',[(0,3)]),('PRINT',[(0,9)]),('DELETE',[(0,2),(3.5,5.5),(7,9)])]
for i,(label,bars) in enumerate(rows):
    vb=vb0-PITCH*(i+1); vm=vb+HT/2
    for a,b in bars: rect(u0+0.2+a,vm-0.6,u0+0.2+b,vm+0.6)
    add('sketch.text',text=label,at=[r(u0+12.0),r(vb)],height=HT,**TXT)
add('sketch.finish'); add('solid.extrude',distance=D,operation='join',targets=['PanelSlope'],name='SlopeSign')
# ---- top: QR field (0.8) + SCAN/FOR/SETUP field + MIC field (0.6)
q=json.load(open('/Users/jimbruges/code/unoq-reminder/enclosure/wall-v7/qr_emboss.json'))
box('QrRecess',-63,-25,-45.5,-7.5,q['floor_z'],H+1,'cut','PanelTop')
box('SetupRecess',-21,6,-45.5,-7.5,H-D,H+1,'cut','PanelTop')
box('MicRecess',46.5,60,-41.5,-35.5,H-D,H+1,'cut','PanelTop')
add('sketch.create',plane={'origin':[0,0,q['floor_z']],'x_dir':[1,0,0],'y_dir':[0,1,0]},name='QrSketch')
for x0,y0,x1,y1 in q['rects_xyxy']: rect(x0,y0,x1,y1)
add('sketch.finish'); add('solid.extrude',distance=r(H-q['floor_z']),operation='join',targets=['PanelTop'],name='QrEmboss')
add('sketch.create',plane={'origin':[0,0,H-D],'x_dir':[1,0,0],'y_dir':[0,1,0]},name='TopSignSketch')
# SCAN/FOR/SETUP at 5 mm: block 22.7 x 21.2 mm, first baseline 5.09 below its top; centred in its field
add('sketch.text',text='SCAN\nFOR\nSETUP',at=[r(-7.5-11.61),r(-26.5+5.53)],height=5.0,**TXT)
add('sketch.text',text='MIC',at=[48.9,-40.0],height=3.5,**TXT)
add('sketch.finish'); add('solid.extrude',distance=D,operation='join',targets=['PanelTop'],name='TopSign')
# ---- bottom: PWR (reads from below, running toward the wall)
box('PwrRecess',60.4,65.4,-40.6,-27.8,-1,D,'cut','PanelBottom')
add('sketch.create',plane={'origin':[0,0,D],'x_dir':[0,1,0],'y_dir':[1,0,0]},name='BottomSignSketch')
add('sketch.text',text='PWR',at=[-38.8,61.4],height=3.0,**TXT)
add('sketch.finish'); add('solid.extrude',distance=D,operation='join',targets=['PanelBottom'],name='BottomSign')
json.dump({'commands':C},open(A+'signage.json','w'))
# ---- front panel: lozenge Qwiic slots (5 x 10, round ends)
C=[]
add('sketch.create',plane={'origin':[0,-Db,0],'x_dir':[1,0,0],'y_dir':[0,0,1]},name='QwiicLozenges')
for xq,zr in ((-23.5,16),(23.5,16),(70.5,16),(-23.5,43.5),(23.5,43.5)):
    add('sketch.slot.center_point',center=[xq,zr],end=[xq,zr+2.5],width=5)
add('sketch.finish'); add('solid.extrude',distance=2*(W+2),direction='symmetric',operation='cut',targets=['PanelFront'],name='QwiicSlots')
json.dump({'commands':C},open(A+'qwiic.json','w'))
print('INTERCOM field',[r(v) for v in FI],'instr field',[r(v) for v in FT],'vb0',r(vb0),'u0',r(u0))
