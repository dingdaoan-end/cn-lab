"""Fourteen-slide, 20-minute AIGlass academic talk.

python experiments/build_20min_academic_slides.py
Frozen Round 1--3 data only. Production programs and earlier decks are untouched.
"""
from __future__ import annotations
import argparse
from collections import Counter
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import zipfile

# The desktop's bundled Python supplies pptx/Pillow. Optional scientific packages
# were installed in this task's temporary dependency folder, not in the project.
TEMP_DEPS=Path(os.environ.get('LOCALAPPDATA',''))/'Temp'/'aiglass_report_deps'
if TEMP_DEPS.exists():sys.path.insert(0,str(TEMP_DEPS))
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_CONNECTOR
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.xmlchemy import OxmlElement
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

ROOT=Path(__file__).resolve().parents[1]
EXP=ROOT/'experiments'
WORK=EXP/'academic20';ASSETS=WORK/'assets';PREVIEW=WORK/'preview'
PPT=ROOT/'AIGlass_AR弱网通信机制研究_20分钟精炼学术版.pptx'
SCRIPT=ROOT/'汇报讲稿_20分钟精炼版.md'
W,H=13.333,7.5
X,R=0.55,12.78
COL={'paper':'FBFBF9','white':'FFFFFF','ink':'0F172A','blue':'1E3A8A',
     'body':'334155','muted':'64748B','line':'CBD5E1','red':'991B1B',
     'green':'065F46','mint':'F0FDF4','pink':'FEF2F2','soft':'F1F5F9'}
R1,R2,R3=[json.loads((EXP/f'round{i}_summary.json').read_text('utf-8')) for i in (1,2,3)]
S=R2['schemes'];CAL=R3['source_calibration'];A=R3['experiment_3a'];B=R3['experiment_3b']
SHAPES=[];FORMULAS=[];IMAGES=[];TABLES=[];PAGES=[]
FORM={
 'mtu':[r'L_{\mathrm{payload}}\leq\mathrm{MTU}-H_{\mathrm{IPv4}}-H_{\mathrm{UDP}}-H_{\mathrm{app}}=1452\ \mathrm{B}',
        r'L=1380\ \mathrm{B},\quad N=\lceil 50000/1380\rceil=37'],
 'frag':[r'P_{\mathrm{FLR}}(p)=1-(1-p)^N',r'F_{\mathrm{eff}}=F(1-\widehat{P}_{\mathrm{FLR}})'],
 'fifo':[r'T_b=\frac{51776\times8}{10^7}=41.421\ \mathrm{ms}',r'E[W_{\mathrm{FIFO}}]=\frac{T_b^2}{2T}=17.157\ \mathrm{ms}'],
 'fifo_q':[r'W_q=\max(0,T_b-(1-q)T)'],
 'prio':[r'S_{\max}=\frac{1428\times8}{10^7}=1.1424\ \mathrm{ms}',r'W_{\mathrm{prio}}=R_{\mathrm{active}}+\sum S_{\mathrm{high,ahead}}'],
 'prio_mean':[r'E[W_{\mathrm{prio}}]=\frac{\sum_i S_i^2}{2T}=0.470695\ \mathrm{ms}'],
 'pacing':[r'\Delta\tau=\frac{\alpha T}{N},\quad Q_i=L_i+\max(0,Q_{i-1}-C_B\Delta\tau)',r'Q_{\mathrm{peak}}=\max_i Q_i,\quad C_B=C/8'],
 'threshold':[r'\alpha_{\mathrm{video}}=\frac{N L_{\max}}{C_BT}=0.8454',r'\alpha_{\mathrm{mixed}}\approx\frac{N L_{\max}}{(C_B-R_{\mathrm{ctrl,B}})T}=0.9125'],
 'fec':[r'P_m=(1-p)^{g_m}(1+g_m p)',r'P_{\mathrm{FLR\_XOR}}=1-\prod_{m=1}^{\lceil N/G\rceil}(1-p)^{g_m}(1+g_mp)'],
 'joint':[r'\max_{Q,G}\ \mathrm{PSNR}(Q)[1-P_{\mathrm{FLR\_XOR}}(N(Q),G,\hat p)]',r'\mathrm{s.t.}\quad N(Q)+K\leq37,\quad K\in\{0,\lceil N(Q)/G\rceil\}'],
 'cong':[r'p_c=\max\left(0,1-\frac{37}{N+K}\right)'],
 'relay':[r'(m+1)T_{\mathrm{hb}}+J<\min(T_{\mathrm{NAT,min}},30\ \mathrm{s})',r'B_{\mathrm{out}}=M R_0,\quad R_0=8.284\ \mathrm{Mbps},\quad M_{\mathrm{tree}}=K^H'],
 'work':[r'V_{\mathrm{FIFO}}(t)=V_{\mathrm{SP}}(t)'],
}

def c(value):return RGBColor.from_string(COL.get(value,value))
def emu(v):return Inches(v)
def tag(slide,shape,kind,group=''):
    shape.name=f'{kind}_{len(slide.shapes):03d}'
    SHAPES.append({'page':len(PAGES),'shape':shape,'kind':kind,'group':group})
    return shape

def rect(sl,x,y,w,h,fill='white',border='line',lw=.75,group=''):
    sh=sl.shapes.add_shape(MSO_SHAPE.RECTANGLE,emu(x),emu(y),emu(w),emu(h))
    sh.fill.solid();sh.fill.fore_color.rgb=c(fill)
    if border:sh.line.color.rgb=c(border);sh.line.width=Pt(lw)
    else:sh.line.fill.background()
    sh._element.spPr.append(OxmlElement('a:effectLst'))
    return tag(sl,sh,'container',group)

def text(sl,txt,x,y,w,h,size=12.5,bold=False,ink='body',font='Microsoft YaHei',align=PP_ALIGN.LEFT,group='',role='text'):
    sh=sl.shapes.add_textbox(emu(x),emu(y),emu(w),emu(h))
    tf=sh.text_frame;tf.clear();tf.word_wrap=True
    tf.margin_left=tf.margin_right=tf.margin_top=tf.margin_bottom=0
    for i,line in enumerate(str(txt).split('\n')):
        p=tf.paragraphs[0] if i==0 else tf.add_paragraph()
        p.alignment=align;p.space_before=Pt(0);p.space_after=Pt(0);p.line_spacing=1.18
        # Latin and Chinese use separate faces. All are explicit in the PPTX.
        for chunk in re.split(r'([\x00-\x7f]+)',line):
            if not chunk:continue
            run=p.add_run();run.text=chunk;run.font.size=Pt(size);run.font.bold=bold;run.font.color.rgb=c(ink)
            run.font.name=(font if font in ['Consolas','SimSun'] else 'Calibri') if chunk.isascii() else font
            rpr=run._r.get_or_add_rPr();ea=OxmlElement('a:ea');ea.set('typeface',font);rpr.append(ea)
    return tag(sl,sh,role,group)

def line(sl,x1,y1,x2,y2,color='ink',width=1.0,arrow=False,group=''):
    sh=sl.shapes.add_connector(MSO_CONNECTOR.STRAIGHT,emu(x1),emu(y1),emu(x2),emu(y2))
    sh.line.color.rgb=c(color);sh.line.width=Pt(width)
    sh._element.spPr.append(OxmlElement('a:effectLst'))
    if arrow:
        tail=OxmlElement('a:tailEnd');tail.set('type','triangle');sh._element.spPr.get_or_add_ln().append(tail)
    return tag(sl,sh,'connector',group)

def render_latex_to_png(lines,out_path,fontsize=13,color='#0F172A',dpi=300):
    """Native 13-pt glyphs; whitespace padding never enlarges the glyphs.

    Single/double-line physical image height is constrained by a transparent
    canvas, not by scaling its width to a slide box. The picture API below only
    receives height = native pixel height / 300 * 0.95.
    """
    lines=lines.split('\n') if isinstance(lines,str) else lines
    assert 1<=len(lines)<=2
    # Render each row separately, then pack its actual ink bounding box. Tall
    # product/summation limits must not collide with the preceding math row.
    ink_rows=[]
    with plt.rc_context({'mathtext.fontset':'cm','font.family':'serif'}):
        for row in lines:
            fig=plt.figure(figsize=(10,.8),dpi=dpi)
            fig.text(0,0,'$'+row+'$',fontsize=fontsize,color=color,va='bottom',ha='left')
            buf=io.BytesIO();fig.savefig(buf,dpi=dpi,transparent=True,bbox_inches='tight',pad_inches=.04);plt.close(fig)
            raw=Image.open(buf).convert('RGBA');ink_rows.append(raw.crop(raw.getchannel('A').getbbox()))
    pad=round(.04*dpi);gap=12
    im=Image.new('RGBA',(max(a.width for a in ink_rows)+2*pad,sum(a.height for a in ink_rows)+2*pad+gap*(len(lines)-1)),(0,0,0,0))
    yy=pad
    for ink in ink_rows:im.alpha_composite(ink,(pad,yy));yy+=ink.height+gap
    im.save(out_path,dpi=(300,300))
    target=math.ceil((.42 if len(lines)==1 else .72)/.95*dpi)
    if im.height<target:
        padded=Image.new('RGBA',(im.width,target),(0,0,0,0));padded.alpha_composite(im,(0,(target-im.height)//2));padded.save(out_path,dpi=(300,300));im=padded
    height=im.height/300*.95
    assert .38<=height<=.50 if len(lines)==1 else .65<=height<=.80,(out_path,height)
    return {'path':Path(out_path),'pixels':im.size,'height':height,'width':im.width/300*.95,'lines':len(lines)}

def math_picture(sl,key,x,y,max_w,group):
    f=FORMULAS_BY_KEY[key]
    assert f['width']<=max_w,(key,f['width'],max_w)
    # DO NOT supply width: preserve the actual formula's physical size.
    sh=sl.shapes.add_picture(str(f['path']),emu(x+(max_w-f['width'])/2),emu(y),height=emu(f['pixels'][1]/300.0*.95))
    tag(sl,sh,'formula',group)
    FORMULAS.append({'page':len(PAGES),'key':key,'height_in':sh.height/914400,'width_in':sh.width/914400,'pixels':f['pixels'],'lines':f['lines']})
    return sh

def theorem(sl,label,key,meaning,x,y,w,h,ink='blue'):
    group=f'theorem{len(PAGES)}_{key}'
    rect(sl,x,y,w,h,group=group)
    line(sl,x,y,x,y+h,ink,3.5,group=group)
    text(sl,label,x+.18,y+.12,w-.36,.22,10.5,True,'ink',group=group)
    f=FORMULAS_BY_KEY[key];fy=y+.40
    math_picture(sl,key,x+.16,fy,w-.32,group)
    text(sl,meaning,x+.18,fy+f['height']+.12,w-.36,h-(fy-y)-f['height']-.18,11,ink='body',group=group)

def style_three_line_table(table):
    """White cells, no vertical/internal lines, exactly three retained rules."""
    for ri,row in enumerate(table.rows):
        for cell in row.cells:
            cell.fill.solid();cell.fill.fore_color.rgb=c('white')
            pr=cell._tc.get_or_add_tcPr()
            for old in list(pr):
                if old.tag in [qn('a:'+e) for e in ['lnL','lnR','lnT','lnB','lnTlToBr','lnBlToTr']]:pr.remove(old)
            for side_index,side in enumerate(['L','R','T','B']):
                ln=OxmlElement('a:ln'+side)
                ln.set('cap','flat');ln.set('cmpd','sng');ln.set('algn','ctr')
                keep=(ri==0 and side in ['T','B']) or (ri==len(table.rows)-1 and side=='B')
                if keep:
                    ln.set('w',str(int((.75 if ri==0 and side=='B' else 1.75)*12700)))
                    fill=OxmlElement('a:solidFill');rgb=OxmlElement('a:srgbClr');rgb.set('val',COL['ink']);fill.append(rgb);ln.append(fill)
                    dash=OxmlElement('a:prstDash');dash.set('val','solid');ln.append(dash)
                else:ln.set('w','0');ln.append(OxmlElement('a:noFill'))
                pr.insert(side_index,ln)
    pr=table._tbl.tblPr
    for key in ['firstRow','lastRow','firstCol','lastCol','bandRow','bandCol']:pr.set(key,'0')
    for old in list(pr):
        if old.tag==qn('a:tableStyleId'):pr.remove(old)

def table(sl,heads,rows,x,y,w,h,widths=None,green=(),red=(),label=''):
    assert len(rows)<=7,(label,len(rows))
    sh=sl.shapes.add_table(len(rows)+1,len(heads),emu(x),emu(y),emu(w),emu(h));t=sh.table
    widths=widths or [w/len(heads)]*len(heads)
    assert abs(sum(widths)-w)<.01,(label,sum(widths),w)
    for col,val in zip(t.columns,widths):col.width=emu(val)
    style_three_line_table(t)
    for ri,vals in enumerate([heads]+rows):
        for ci,value in enumerate(vals):
            cell=t.cell(ri,ci);cell.margin_left=emu(.06);cell.margin_right=emu(.06);cell.margin_top=emu(.035);cell.margin_bottom=emu(.035)
            cell.vertical_anchor=MSO_ANCHOR.MIDDLE
            cell.text_frame.clear();cell.text_frame.word_wrap=True
            for pi,value_line in enumerate(str(value).split('\n')):
                p=cell.text_frame.paragraphs[0] if pi==0 else cell.text_frame.add_paragraph()
                p.space_before=p.space_after=Pt(0);p.line_spacing=1.05
                p.alignment=PP_ALIGN.LEFT if ci==0 else PP_ALIGN.RIGHT
                if ri==0:p.alignment=PP_ALIGN.LEFT if ci==0 else PP_ALIGN.CENTER
                r=p.add_run();r.text=value_line;r.font.name='Calibri';r.font.size=Pt(11 if ri==0 else 10.5);r.font.bold=ri==0;r.font.color.rgb=c('ink')
                ea=OxmlElement('a:ea');ea.set('typeface','Microsoft YaHei');r._r.get_or_add_rPr().append(ea)
                if ri-1 in green or ri-1 in red:
                    cell.fill.fore_color.rgb=c('mint' if ri-1 in green else 'pink')
                    if ri>0:r.font.bold=True;r.font.color.rgb=c('green' if ri-1 in green else 'red')
    tag(sl,sh,'table',label)
    TABLES.append({'page':len(PAGES),'shape':sh,'label':label,'data_rows':len(rows)})
    return sh

def image_fit(sl,path,x,y,w,h,kind='figure'):
    im=Image.open(path);iw,ih=im.size;s=min(w/iw,h/ih);ww,hh=iw*s,ih*s
    sh=sl.shapes.add_picture(str(path),emu(x+(w-ww)/2),emu(y+(h-hh)/2),width=emu(ww),height=emu(hh))
    tag(sl,sh,'image',kind)
    IMAGES.append({'page':len(PAGES),'name':Path(path).name,'pixels':[iw,ih],'width_in':ww,'height_in':hh,'sha256':hashlib.sha256(Path(path).read_bytes()).hexdigest()})
    return sh

def new(prs,title,kicker,invariant='L=1380 B | N=37 | C=10 Mbps | 20 fps'):
    sl=prs.slides.add_slide(prs.slide_layouts[6]);PAGES.append({'title':title,'kicker':kicker})
    sl.background.fill.solid();sl.background.fill.fore_color.rgb=c('paper')
    text(sl,kicker,X,.32,12.23,.19,9.5,True,'red','Consolas',role='header')
    text(sl,title,X,.56,9.05,.39,21,True,'ink','SimSun',role='header')
    text(sl,invariant,9.77,.59,3.01,.28,9.5,ink='muted',font='Consolas',align=PP_ALIGN.RIGHT,role='header')
    line(sl,X,1.05,R,1.05,'ink',1.25)
    text(sl,'AIGlass / 计算机通信与网络课程设计',X,7.17,10,.17,9,ink='muted',role='footer')
    text(sl,f'{len(PAGES):02d} / 14',11.5,7.15,1.28,.20,9.5,ink='muted',font='Consolas',align=PP_ALIGN.RIGHT,role='footer')
    return sl

def packet(sl,fields,x,y,w,h,group,offsets=True):
    """Twenty one-byte vector cells; labels span actual field widths."""
    unit=w/20;start=0
    for i in range(20):
        rect(sl,x+i*unit,y,unit,h,'white','line',.55,group)
        if offsets:text(sl,str(i),x+i*unit,y-.28,unit,.18,9.5,ink='muted',font='Consolas',align=PP_ALIGN.CENTER,group=group)
    for name,n in fields:
        # White field label plate hides only its internal grid portions.
        ww=n*unit;rect(sl,x+start*unit+.012,y+.10,ww-.024,h-.20,'white',None,group=group)
        text(sl,name,x+start*unit+.025,y+.16,ww-.05,h-.22,11,True,'ink',align=PP_ALIGN.CENTER,group=group)
        line(sl,x+start*unit,y,x+start*unit,y+h,'ink',.9,group=group)
        start+=n
    assert start==20
    line(sl,x+w,y,x+w,y+h,'ink',.9,group=group)

def queue(sl,x,y,w,kind='queue'):
    """Native queue slots, classifier, non-preemptive service and egress."""
    g=f'{kind}_{len(PAGES)}'
    rect(sl,x+.15,y+.85,1.05,.70,'white','line',group=g)
    text(sl,'业务分类',x+.22,y+1.06,.91,.25,12,True,'ink',align=PP_ALIGN.CENTER,group=g)
    for yy,n,label,fill in [(y+.25,3,'Q_high / 92 B 控制','mint'),(y+1.75,5,'Q_low / 1428 B 视频','soft')]:
        text(sl,label,x+1.45,yy-.25,3.4,.22,11,True,'green' if fill=='mint' else 'body',group=g)
        for j in range(n):
            rect(sl,x+1.5+j*.43,yy,.36,.45,fill,'line',group=g)
        line(sl,x+1.2,y+1.2,x+1.35,y+1.2,'body',group=g)
        line(sl,x+1.35,y+1.2,x+1.35,yy+.225,'body',group=g)
        line(sl,x+1.35,yy+.225,x+1.46,yy+.225,'body',1,True,g)
        line(sl,x+3.75,yy+.225,x+4.16,yy+.225,'body',1,False,g)
        line(sl,x+4.16,yy+.225,x+4.16,y+1.22,'body',1,False,g)
    rect(sl,x+4.30,y+.80,1.2,.80,'white','blue',group=g)
    text(sl,'非抢占\n服务选择',x+4.38,y+.95,1.04,.55,11,True,'blue',align=PP_ALIGN.CENTER,group=g)
    line(sl,x+4.16,y+1.22,x+4.27,y+1.22,'blue',1.3,True,g)
    line(sl,x+5.52,y+1.22,x+5.92,y+1.22,'blue',1.3,True,g)
    text(sl,'10 Mbps',x+4.85,y+1.82,1.15,.22,10.5,ink='muted',group=g)

def arow(p,scenario):return next(r for r in R1['experiment_1a'] if r['p']==p and r['scenario']==scenario)
def bpoint(p,st):return next(r for r in B if r['wireless_p']==p and r['strategy']==st)

def build(prs):
    sl=new(prs,'AR 弱网通信机制研究','COMPUTER NETWORKS & COMMUNICATIONS // COURSE DESIGN REPORT','20 MIN / RESEARCH PRESENTATION')
    text(sl,'无线弱网下 AR 智能眼镜多模态异构流\n微突发抑制与源–信道联合抗丢包机制',X,1.48,12.23,1.15,29,True,'ink','SimSun')
    text(sl,'Frame-level Packet Pacing · Non-Preemptive Priority Queueing\nBlock XOR-FEC · Joint Rate Allocation',X,2.92,12.23,.65,13,ink='muted')
    metrics=[('高优控制流 P99 排队时延','40.949 → 1.126 ms','−97.25%','Priority / 联合 α=0.85'),('瓶颈缓冲区瞬时峰值积压','51.840 → 1.520 kB','−97.07%','Pacing α=0.92 + Priority'),('2% 丢包下预算内有效帧率','9.38 → 19.70 fps','+110.0%','Joint adaptation / 37 包槽预算')]
    for i,(label,val,gain,context) in enumerate(metrics):
        x=X+i*4.16;g=f'metric{i}'
        rect(sl,x,4.05,3.91,1.77,group=g);line(sl,x,4.05,x,5.82,'blue',3.5,group=g)
        text(sl,label,x+.17,4.24,3.56,.35,12,True,'ink',group=g)
        text(sl,val,x+.17,4.79,3.56,.43,21,True,'blue',group=g)
        text(sl,gain,x+.17,5.31,1.5,.29,16,True,'green',group=g)
        text(sl,context,x+.17,6.04,3.56,.25,10.5,ink='muted')
    text(sl,'以生产分片与 JPEG 编解码为基底的协议机制研究',X,6.66,12.23,.25,12,ink='body')

    sl=new(prs,'共享上行瓶颈引出多模态流量的双重冲突','01 // SYSTEM FOUNDATION & PROBLEM STATEMENT','VIDEO / CONTROL / CLOUD')
    image_fit(sl,ROOT/'docs/stage2_results/stage2_hud_preview.png',X,1.35,5.00,3.70,'synthetic_HUD')
    text(sl,'本地 YOLOv8n / Haar 快通道\n云端 GLM 请求与文本模型回退\n公网 UDP 房间中继与 AR HUD',X,5.36,5.0,1.12,13,ink='body')
    heads=['业务流','包长 / 频率','QoS 敏感度']
    table(sl,heads,[['遥测 / 控制','GTP 11 B；测试 64 B / 1 kHz','尾时延'],['视频分片','50 kB / 帧；20 fps','连续性 / 新鲜度'],['GLM 事务','按请求触发；HTTP/SDK','完整交付']],5.9,1.45,6.88,1.85,[1.43,3.35,2.10],label='traffic')
    for yy,title,body in [(3.67,'时间维度 / Micro-burst blocking','50 kB 单帧集中入队\n64 B 控制包出现 40 ms 级等待'),(5.21,'空间维度 / Fragility amplification','独立片擦除放大为整帧失败\n冗余超预算进一步引入自拥塞')]:
        g='pain'+str(yy);rect(sl,5.9,yy,6.88,1.26,'white','red',.75,g)
        text(sl,title,6.10,yy+.14,6.47,.27,13,True,'red',group=g)
        text(sl,body,6.10,yy+.54,6.47,.54,12.5,group=g)

    sl=new(prs,'显式 MTU 分片确立可寻址的恢复边界','02 // PROTOCOL AUDIT & APPLICATION FRAGMENTATION')
    text(sl,'VR 源分片 / !2sIHHHQ / 20 B 大端序',X,1.35,12.23,.30,13,True,'ink')
    packet(sl,[('magic\n2 B',2),('frame_id\n4 B',4),('total\n2 B',2),('seq\n2 B',2),('len\n2 B',2),('ts_ms\n8 B',8)],X,2.0,12.23,.85,'vr_header')
    theorem(sl,'Proposition 1 · MTU-safe application fragmentation','mtu','1500 − 20 − 8 − 20 = 1452 B；选取 1380 B 留出余量。',X,3.30,5.75,2.06)
    table(sl,['模式','默认 60000 B','显式 1400 B'],[['应用源片','N = 1','N = 37'],['IPv4 视角','MTU1500 下推算 34 片','36×1428 + 368 B'],['恢复粒度','内核数据报重组','应用序号可寻址'],['视频线上','大报文依赖底层行为','51776 B / 8.284 Mbps']],6.60,3.35,6.18,2.00,[1.28,2.35,2.55],label='fragment_modes')
    text(sl,'分片的意义是暴露擦除位置，为应用层纠错提供边界',X,5.95,12.23,.43,17,True,'blue')
    text(sl,'链路模型：IPv4 无选项、MTU 1500 B、允许分片；生产默认参数与研究配置分别列示。',X,6.54,12.23,.26,11,ink='muted')

    sl=new(prs,'2% 片擦除在基线中放大为 54.5% 帧损毁','03 // BASELINE I — FRAME FRAGILITY AMPLIFICATION')
    theorem(sl,'Proposition 2 · All fragments are required','frag','无纠错时，任一源片缺失都会使本帧无法完整重组。',X,1.36,4.85,1.94,ink='red')
    rows=[]
    for p in [0,.005,.01,.02,.05,.1]:
        r34=arow(p,'native_ipv4_mtu');r37=arow(p,'mtu_safe_app')
        rows.append([f'{p:.1%}',f"{100*r34['theory_flr']:.1f}/{100*r34['measured_flr']:.1f}",f"{100*r37['theory_flr']:.1f}/{100*r37['measured_flr']:.1f}",f"{r34['effective_fps_20']:.2f}/{r37['effective_fps_20']:.2f}"])
    text(sl,'FLR：理论/实测 %；FPS：N34/N37',X,3.57,4.85,.26,10.5,ink='muted')
    table(sl,['片 p','N34 FLR','N37 FLR','有效 fps'],rows,X,3.96,4.85,2.43,[.60,1.38,1.38,1.49],red=(3,),label='r1_flr')
    image_fit(sl,EXP/'fig1_baseline_fragility.png',5.70,1.50,7.08,3.35)
    text(sl,'54.50% 坏帧率 / 9.10 fps',5.93,5.05,6.62,.46,24,True,'red')
    text(sl,'理论 N37：52.65% FLR\n每点 1000 帧；Round 1 共 27000 帧',5.93,5.72,6.62,.75,13)

    sl=new(prs,'平均负载 90.2% 时控制包 P99 仍达 40.95 ms','04 // BASELINE II — FRAME BURSTS BLOCK CONTROL')
    theorem(sl,'Theorem 1 · Random-phase FIFO waiting','fifo','低控制负载积分；帧周期 T = 50 ms。',X,1.36,4.85,1.80,ink='red')
    math_picture(sl,'fifo_q',X+.05,3.25,4.75,'fifo_quantile')
    rows=[['低负载理论 Mean','17.157 ms'],['20 万相位 Mean','17.157 ms'],['压力 Mean / P50','18.502 / 18.214 ms'],['压力 P95 / P99','39.096 / 40.949 ms'],['压力 Max / SD','41.378 / 12.975 ms'],['Peak Buffer','51.840 kB']]
    table(sl,['比较口径','结果'],rows,X,3.94,4.85,2.39,[2.22,2.63],red=(3,5),label='r1_fifo')
    image_fit(sl,EXP/'fig2_baseline_microburst_queue.png',5.70,1.50,7.08,3.35)
    text(sl,'51.840 kB 瞬时积压',5.93,5.04,6.62,.46,24,True,'red')
    text(sl,'视频 8.284 + 控制 0.736 = 9.020 Mbps\n64 B 载荷 → 92 B 线上报文，1 kHz 压力',5.93,5.71,6.62,.73,13)

    sl=new(prs,'整形、服务次序与纠错预算分别控制失效来源','05 // ORTHOGONAL TRANSPORT MECHANISMS','PACING / PRIORITY / FEC')
    cols=[X,4.73,8.91]
    for i,(title,sub) in enumerate([('A  发送端 Pacer','控制分片进入队列的时刻'),('B  瓶颈双队列','控制高低优先级服务次序'),('C  编解码联合分配','控制源片与校验片的总预算')]):
        text(sl,title,cols[i],1.40,3.87,.35,15,True,'blue')
        text(sl,sub,cols[i],1.91,3.87,.34,12)
    # Packet train reshaped into regularly spaced arrivals, using native cells.
    g='pacer_drawing';text(sl,'37 个视频分片',X,2.66,3.85,.26,11.5,True,'ink',group=g)
    for j in range(9):rect(sl,X+j*.31,3.15,.26,.44,'soft','line',group=g)
    funnel=sl.shapes.add_shape(MSO_SHAPE.TRAPEZOID,emu(1.55),emu(3.76),emu(.95),emu(.38))
    funnel.rotation=180;funnel.fill.solid();funnel.fill.fore_color.rgb=c('white');funnel.line.color.rgb=c('blue');funnel.line.width=Pt(.9)
    funnel._element.spPr.append(OxmlElement('a:effectLst'));tag(sl,funnel,'container',g)
    text(sl,'Pacer',1.71,3.83,.63,.19,10,True,'blue',align=PP_ALIGN.CENTER,group=g)
    line(sl,2.05,4.15,2.05,4.27,'blue',1.1,True,g)
    for j in range(6):
        xx=X+j*.58;rect(sl,xx,4.32,.26,.44,'white','blue',group=g)
        line(sl,xx+.13,4.92,xx+.13,5.06,'muted',.7,group=g)
    line(sl,X,5.04,3.94,5.04,'muted',.7,True,g)
    text(sl,'间隔 Δτ = αT/N',X,5.32,3.85,.35,13,True,'blue')
    # Compact dual queue with vector slots and a gate.
    g='compact_queues'
    for yy,num,txt,fill in [(2.86,3,'Q_high / 92 B','mint'),(4.05,6,'Q_low / 1428 B','soft')]:
        text(sl,txt,4.73,yy-.32,3.5,.23,11,True,'ink',group=g)
        for j in range(num):rect(sl,4.73+j*.37,yy,.31,.43,fill,'line',group=g)
        line(sl,4.73+(num-1)*.37+.31,yy+.215,7.44,yy+.215,'blue',1,group=g)
        line(sl,7.44,yy+.215,7.44,3.63,'blue',1,group=g)
    rect(sl,7.59,3.21,.62,.84,'white','blue',group=g)
    text(sl,'SP',7.64,3.48,.52,.26,12,True,'blue',align=PP_ALIGN.CENTER,group=g)
    line(sl,7.44,3.63,7.56,3.63,'blue',1.1,True,g)
    text(sl,'不打断当前在服片',4.73,5.32,3.85,.35,13,True,'blue')
    g='source_budget';text(sl,'JPEG Q → 源片 N(Q)',8.91,2.73,3.87,.30,12.5,True,'ink',group=g)
    for j in range(7):rect(sl,8.91+j*.46,3.30,.38,.48,'soft','line',group=g)
    text(sl,'XOR → 校验 K',8.91,4.03,3.87,.28,12.5,True,'ink',group=g)
    for j in range(2):rect(sl,8.91+j*.46,4.56,.38,.48,'mint','line',group=g)
    text(sl,'N + K ≤ 37',8.91,5.32,3.87,.35,13,True,'blue')
    line(sl,4.05,3.65,4.48,3.65,'ink',1.3,True,'pipeline_link')
    line(sl,8.34,3.65,8.67,3.65,'ink',1.3,True,'pipeline_link')
    line(sl,11.0,5.83,11.0,6.27,'muted',1,group='feedback')
    line(sl,11.0,6.27,2.04,6.27,'muted',1,group='feedback')
    line(sl,2.04,6.27,2.04,5.83,'muted',1,True,'feedback')
    text(sl,'丢包状态反馈 / 联合预算调整',4.47,6.53,5.1,.29,12,ink='muted',align=PP_ALIGN.CENTER)

    sl=new(prs,'非抢占优先级将等待压缩至单分片服务尺度','06 // MECHANISM I — NON-PREEMPTIVE PRIORITY')
    theorem(sl,'Theorem 2 · Residual service time bound','prio','无先行高优积压时，等待至多一个在服视频片。',X,1.40,6.00,2.02)
    theorem(sl,'Theorem 3 · Second moment at low probe load','prio_mean','20 万相位探针：0.470694 ms，误差 < 0.0003 ms。',X,3.77,6.00,1.62)
    text(sl,'高优包到达时，先完成在服片，再越过低优积压',6.88,1.42,5.90,.26,12.5,True,'ink')
    g='priority_timeline'
    labels=[('在服视频 k',1.35,'soft'),('控制',.65,'mint'),('视频 k+1',1.2,'white'),('视频 k+2',1.2,'white')]
    xx=6.98
    for label,ww,fill in labels:
        rect(sl,xx,2.29,ww,.56,fill,'line',group=g);text(sl,label,xx+.03,2.46,ww-.06,.24,10.5,True,'ink',align=PP_ALIGN.CENTER,group=g);xx+=ww+.10
    line(sl,7.88,1.99,7.88,2.24,'red',1.2,True,g)
    text(sl,'高优到达',7.25,1.70,1.27,.23,10.5,ink='red',align=PP_ALIGN.CENTER,group=g)
    line(sl,6.98,3.03,12.30,3.03,'muted',.9,True,g)
    table(sl,['指标 ms','FIFO','Priority'],[[k,f"{S['S1_burst_fifo'][v]:.3f}",f"{S['S3_burst_priority'][v]:.3f}"] for k,v in [('Mean','mean_ms'),('P50','p50_ms'),('P95','p95_ms'),('P99','p99_ms'),('Max','max_ms')]],6.88,3.65,5.90,2.11,[2.14,1.88,1.88],green=(3,),label='priority_metrics')
    text(sl,'P99 降幅 97.25%',6.88,6.11,5.90,.45,23,True,'green')
    text(sl,'本次 Max 1.139 ms；单片服务 1.1424 ms',X,6.25,6.0,.30,12.5,ink='blue')

    sl=new(prs,'控制负载使临界步进因子从 0.8454 右移','07 // MECHANISM II — EXACT PACING RECURRENCE')
    theorem(sl,'Theorem 4 · Byte-level Lindley recurrence','pacing','短尾仅 368 B；低 α 时峰值可先出现在第 36 片。',X,1.42,6.05,2.10)
    theorem(sl,'Theorem 5 · Load-coupled pacing threshold','threshold','Rctrl,B = 92000 B/s；混合流体边界约 0.9125。',X,3.91,6.05,2.08)
    rows=[]
    for a in [.5,.7,.8,.85,.9,.92,.95]:
        s=S[f'S2_pacing_{a:g}_fifo'];rows.append([f'{a:.2f}',f"{s['delta_ms']:.3f}",f"{s['supplied_shortcut_peak_kB']:.3f}",f"{s['video_only_exact_peak_kB']:.3f}",f"{s['peak_buffer_kB']:.3f}"])
    text(sl,'精确纯视频递推与保留控制负载的 DES 对比',6.88,1.45,5.90,.32,12.5,True,'ink')
    table(sl,['α','Δ ms','快捷 kB','视频 kB','混合 kB'],rows,6.88,2.12,5.90,3.16,[.55,.90,1.40,1.40,1.65],green=(3,5,6),label='pacing_threshold')
    text(sl,'α=0.85：4.927 kB\nα=0.92：1.520 kB',6.88,5.79,5.90,.78,20,True,'green')
    text(sl,'纯视频阈值对应“无片间等待积压”，仍有在服包。',X,6.45,6.05,.31,11,ink='muted')

    sl=new(prs,'Pacing 削减积压，Priority 缩短控制等待','08 // ROUND 2 — ORTHOGONAL ABLATION & WORK CONSERVATION')
    image_fit(sl,EXP/'fig3_round2_pacing_priority.png',X,1.25,12.23,3.35)
    theorem(sl,'Corollary 1 · Work-conservation invariant','work','相同到达与持续工作时，服务次序不改变总工作量。\nS1 与 S3 均为 51.840 kB。',X,4.91,4.35,1.96)
    names=[('S1 Burst/FIFO','S1_burst_fifo'),('S2 α.85/FIFO','S2_pacing_0.85_fifo'),('S3 Burst/SP','S3_burst_priority'),('S4 α.85/SP','S4_pacing_0.85_priority'),('Ext α.92/SP','extra_pacing_0.92_priority')]
    rows=[[lab]+[f'{S[n][k]:.3f}' for k in ['peak_buffer_kB','mean_ms','p95_ms','p99_ms','max_ms']] for lab,n in names]
    table(sl,['方案','Peak kB','Mean','P95','P99','Max'],rows,5.16,4.91,7.62,1.96,[2.17,1.09,1.09,1.09,1.09,1.09],green=(3,4),red=(0,),label='r2_ablation')

    sl=new(prs,'组内单校验 XOR 将擦除恢复到完整 JPEG','09 // MECHANISM III — SELF-CONTAINED BLOCK XOR FEC','N=37 | G∈{8,6,4} | 36000 FRAMES')
    text(sl,'XF 校验头 / !2sIHHHHIH / 20 B',X,1.41,5.80,.30,13,True,'ink')
    packet(sl,[('XF\n2',2),('frame\n4',4),('N\n2',2),('start\n2',2),('gₘ\n2',2),('L\n2',2),('frame_B\n4',4),('G\n2',2)],X,2.16,5.80,.77,'xf_header')
    text(sl,'短片补零到 1380 B，恢复后按 frame_B 截断\n源片 + 组校验自包含；531 项边界检查',X,3.28,5.80,.75,12.5)
    theorem(sl,'Theorem 6 · Exact per-group recovery probability','fec','末组使用实际 gₘ；每组最多恢复 1 个源片擦除。',X,4.40,5.80,2.09)
    rows=[]
    for p in [.005,.01,.02,.03,.05,.1]:
        vals=[]
        for g in [0,8,6,4]:
            r=next(r for r in A if r['p']==p and r['G']==g);vals.append(f"{100*r['theory_flr']:.2f}/{100*r['measured_flr']:.2f}\n{r['effective_fps']:.2f} fps")
        rows.append([f'{p:.1%}']+vals)
    text(sl,'理论/实测 FLR（%）；第二行：有效 fps',6.66,1.43,6.12,.31,12.5,True,'ink')
    table(sl,['p','No FEC','G8 K5','G6 K7','G4 K10'],rows,6.66,2.10,6.12,3.06,[.52,1.40,1.40,1.40,1.40],green=(2,),label='xor_theory')
    text(sl,'2% 丢包：51.90% → 3.90%',6.66,5.31,6.12,.43,22,True,'green')
    text(sl,'有效 FPS：9.62 → 19.22\nG8 / G6 / G4：18.90 / 19.00 / 19.22 fps',6.66,5.98,6.12,.74,13)

    sl=new(prs,'源编码与 FEC 共用预算，避免冗余自拥塞','10 // MECHANISM IV — JOINT SOURCE–CHANNEL ALLOCATION','37 PACKET SLOTS / FRAME')
    text(sl,'同一 512×384 高频纹理原图，实际 JPEG 编码',X,1.43,5.50,.31,12.5,True,'ink')
    qs=[30,40,50,55,70,80,90]
    table(sl,['Q','JPEG B','N','Mbps','PSNR'],[[r['quality'],r['jpeg_bytes'],r['N'],f"{r['source_wire_mbps']:.3f}",f"{r['psnr_db']:.3f}"] for r in CAL if r['quality'] in qs],X,2.09,5.50,3.10,[.45,1.45,.55,1.40,1.65],green=(0,),label='jpeg_rd')
    text(sl,'Q55 → Q30：字节减少 44.2%\n该原图 PSNR 下降 0.212 dB',X,5.70,5.50,.81,18,True,'green')
    g='static_fec_trap';rect(sl,6.40,1.40,6.38,2.29,'white','red',.75,g)
    text(sl,'Static FEC Trap',6.60,1.57,5.98,.25,11,True,'red',font='Consolas',group=g)
    text(sl,'37 源片 + 10 校验 = 47 包，超额 27.03%\n视频 10.569 + 控制 0.736 = 11.305 Mbps\n2% 无线丢包 + 预算惩罚：仅 0.70 fps',6.60,1.99,5.98,.93,13,True,'red',group=g)
    math_picture(sl,'cong',6.62,3.00,5.94,g)
    theorem(sl,'Theorem 7 · Budget-constrained rate allocation','joint','从离散 Q/G 候选中最大化 PSNR × 理论交付率。',6.40,4.13,6.38,2.20)

    sl=new(prs,'预算内自适应在 2% 丢包下恢复至 19.70 fps','11 // ROUND 3 — BYTE-EXACT FEC & JOINT ADAPTATION','3A: 36000 + 3B: 39000 FRAMES')
    image_fit(sl,EXP/'fig4_round3_fec_adaptation.png',X,1.23,12.23,3.35)
    text(sl,'FPS 单元格为 无惩罚理论/含惩罚实测；S1 8.284 Mbps，S2 10.569 Mbps；其余列为自适应工作点',X,4.68,12.23,.23,10.5,ink='muted')
    rows=[]
    for p in [0,.01,.02,.05,.1]:
        a,b,j=[bpoint(p,st) for st in ['baseline','naive_static_fec','joint_adaptation']]
        rows.append([f'{p:.0%}',f"{a['theory_fps_without_congestion_penalty']:.2f}/{a['effective_fps']:.2f}",f"{b['theory_fps_without_congestion_penalty']:.2f}/{b['effective_fps']:.2f}",f"{j['theory_fps_without_congestion_penalty']:.2f}/{j['effective_fps']:.2f}",f"{j['quality']}/{j['G'] or '—'}",f"{j['N']}+{j['K']}",f"{j['offered_wire_mbps']:.3f}",f"{j['measured_reward_db_times_delivery']:.3f}"])
    table(sl,['p','S1 FPS T/E','S2 FPS T/E','Joint FPS T/E','Q/G','N+K','Mbps','效用'],rows,X,5.02,12.23,1.93,[.50,1.95,1.95,2.15,.80,1.05,1.30,2.53],green=(2,3),label='joint_workpoints')

    sl=new(prs,'以真实队列与反馈闭环检验模型的适用边界','12 // THREATS TO VALIDITY & SYSTEM INTEGRATION','MODEL → FINITE QUEUE → REAL LINK')
    theorem(sl,'Proposition 3 · Relay keepalive & fan-out capacity','relay','8 s 心跳、30 s TTL；1 Gbps 理想约 120 路视频副本。',X,1.42,5.87,2.12)
    table(sl,['有效性维度','本阶段设定'],[['队列与链路','无限缓冲 DES，10 Mbps，5 ms 传播'],['业务压力','20 fps + 1 kHz 控制；默认视频 15 fps'],['丢包与预算','IID 无线擦除 + 独立预算稀释'],['估计与质量','理想 p̂=p；单合成图相对 PSNR'],['实现证据','VR/GTP/Relay 原型；优化为实验扩展'],['时延与恢复','优先级界含高优积压；未合测恢复截止期']],X,3.91,5.87,2.55,[1.35,4.52],label='validity')
    steps=[('01','协议协商与截止时间','protocol.py：VR/XF 兼容与组帧超时'),('02','Pacer 与有界队列接入','发送端步进，中继出口双队列服务'),('03','有限缓冲与真实弱网','netns + tc：10mbit / limit 30 / 抓包统计'),('04','状态反馈闭环','滑动窗口 + EWMA，检验估计误差与振荡')]
    for i,(n,title,body) in enumerate(steps):
        yy=1.49+i*1.29;g=f'roadmap{i}'
        text(sl,n,6.89,yy,.48,.35,19,True,'blue','Consolas',group=g)
        text(sl,title,7.59,yy,5.19,.31,14,True,'ink',group=g)
        text(sl,body,7.59,yy+.45,5.19,.50,12,group=g)
        if i<3:line(sl,7.12,yy+.58,7.12,yy+1.16,'line',1.1,True,g)

    sl=new(prs,'以机制分工与数学边界提升 AR 弱网可用性','13 // CONCLUSIONS & DISCUSSION','102000 FRAMES / 26000 CONTROL PACKETS')
    rows=[['MTU 显式分片','20 B VR；L=1380，N=37','应用可寻址恢复','51776 B / 帧'],['非抢占 Priority','在服剩余时间 + 高优积压','解除控制帧级等待','P99 −97.25%'],['帧内 Pacing','Lindley 递推；αmixed≈0.9125','削减瞬时缓冲积压','Peak −97.07% @ α.92'],['XOR + 联合分配','组恢复乘积；N+K≤37','预算内提升帧交付','2%：9.38 → 19.70 fps']]
    table(sl,['贡献','模型与约束','解决问题','量化结果'],rows,X,1.60,12.23,2.82,[2.08,4.27,2.70,3.18],green=(1,2,3),label='conclusions')
    text(sl,'感谢聆听',X,5.09,12.23,.54,28,True,'ink','SimSun',align=PP_ALIGN.CENTER)
    text(sl,'Questions & Discussion',X,5.93,12.23,.43,21,ink='blue',font='Georgia',align=PP_ALIGN.CENTER)
    text(sl,'Reproducible Seed: 20261111 | 102,000 Frames & 26,000 Control Packets Verified',X,6.58,12.23,.26,10.5,ink='muted',font='Consolas',align=PP_ALIGN.CENTER)

def validate(prs):
    assert len(prs.slides)==14
    errors=[];overlap=[]
    for e in SHAPES:
        sh=e['shape'];x,y,w,h=[v/914400 for v in [sh.left,sh.top,sh.width,sh.height]]
        if x<-.005 or y<-.005 or x+w>W+.005 or y+h>H+.005:errors.append((e['page'],sh.name,[x,y,w,h]))
    # Backgrounds, border lines and diagram labels intentionally contain one
    # another. Check all unrelated content objects, including tables/images.
    content=[e for e in SHAPES if e['kind'] not in ['container','connector']]
    for i,a in enumerate(content):
        for b in content[i+1:]:
            if a['page']!=b['page']:continue
            if a['group'] and a['group']==b['group']:continue
            sa,sb=a['shape'],b['shape']
            dx=min(sa.left+sa.width,sb.left+sb.width)-max(sa.left,sb.left)
            dy=min(sa.top+sa.height,sb.top+sb.height)-max(sa.top,sb.top)
            if dx>Inches(.018) and dy>Inches(.018):overlap.append([a['page'],sa.name,sb.name,round(dx/914400,3),round(dy/914400,3)])
    for f in FORMULAS:
        assert f['height_in']<=.80
        assert (.38<=f['height_in']<=.50) if f['lines']==1 else (.65<=f['height_in']<=.80)
        assert abs(f['height_in']-f['pixels'][1]/300*.95)<2e-6
    for x in TABLES:
        t=x['shape'].table;assert len(t.rows)-1<=7
        for ri,row in enumerate(t.rows):
            for cell in row.cells:
                pr=cell._tc.get_or_add_tcPr()
                for side in ['L','R','T','B']:
                    ln=pr.find(qn('a:ln'+side));assert ln is not None
                    rule=(ri==0 and side in ['T','B']) or (ri==len(t.rows)-1 and side=='B')
                    assert (ln.find(qn('a:noFill')) is None)==rule,(x['page'],ri,side)
                    if rule:assert int(ln.get('w'))==int((.75 if ri==0 and side=='B' else 1.75)*12700)
                assert cell.fill.fore_color.rgb in [c('white'),c('mint'),c('pink')]
    for item in IMAGES:
        assert abs(item['width_in']/item['height_in']-item['pixels'][0]/item['pixels'][1])<1e-6
    sources={f'round{i}_summary.json':hashlib.sha256((EXP/f'round{i}_summary.json').read_bytes()).hexdigest() for i in (1,2,3)}
    result={'slides':14,'duration_seconds':sum(DURATIONS),'canvas_inches':[W,H],'formula_count':len(FORMULAS),'formulas':FORMULAS,'table_count':len(TABLES),'three_line_tables':True,'table_rows':[{'page':a['page'],'data_rows':a['data_rows']} for a in TABLES],'images':IMAGES,'bounds_errors':errors,'unintended_content_overlaps':overlap,'data_sha256':sources,'native_packet_diagrams':'VR and XF 20-byte cells; dual queues and timeline','portraits_excluded':True}
    (WORK/'validation.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf-8')
    assert not errors,errors
    assert not overlap,overlap
    return result

DURATIONS=[30,90,90,90,90,90,90,90,120,90,90,120,90,30]
SPEECH=[
'''各位老师好，这次聚焦 AR 智能眼镜弱网通信的两个问题：视频突发为什么会堵住控制小包，单片丢失为什么会放大为整帧损毁。三个指标贯穿汇报：控制 P99 从约 41 降到 1.13 毫秒，峰值从 51.84 降到 1.52 千字节，2% 丢包下有效帧率从 9.38 提高到 19.70。下面解释机制和成立条件。''',
'''先用这一页交代系统基底。左侧是无人像的合成 HUD 预览，能够看到检测叠加区域和心率、电量显示。现有软件原型包括摄像头 JPEG 图传、公网 UDP 房间中继、本地 YOLO 或 Haar 检测，以及按需调用的 GLM 云端交互。云端文本入口对特定限流错误切换备用模型。
右上把业务抽象成三类。视频是一帧几十千字节、连续高吞吐；心率或告警报文很短，却更关心尾时延；大模型请求则是按需触发的可靠事务。GTP 心率整包是 11 字节，而后面的 64 字节、每秒一千包是专门构造的控制压力，两者不是同一个生产频率。
今天只深挖右下两个矛盾。时间上，一帧视频集中进入 FIFO，控制包即使只有几十字节，也可能排在几十个视频片后面。空间上，一帧必须收齐所有片，独立小概率擦除会累积成很高的坏帧率。直接添加校验虽能恢复擦除，却可能挤爆预算。因此我们需要同时讨论进入队列的时刻、服务次序和总发送字节。''',
'''协议审计先看上方原生字节格。生产视频头采用网络字节序，二十个字节从偏移零到十九，依次存 magic、帧号、总片数、片序号、有效长度和时间戳。帧号与序号让应用知道究竟缺哪一片。
但代码默认 max_datagram 是六万。对五万字节 JPEG 来说，应用层实际上只产生一个 UDP 数据报。如果假设 IPv4 MTU 为一千五百、没有 IP 选项且允许分片，那么五万零二十八字节的 IP 载荷会切成三十四个内核片。丢失一个内核片，应用拿不到完整 UDP 数据报，也无法根据源片序号做 FEC。这个三十四是给定条件下的推算，不是本轮抓包记录。
左下公式先减去 IPv4、UDP 和应用头，得到最大载荷一千四百五十二字节。研究配置再保守选一千三百八十，显式数据报上限一千四百，于是产生三十七片。右表保留短尾：前三十六个线上包各一千四百二十八字节，末片三百六十八，总计五万一千七百七十六。乘二十帧后是八点二八四兆。这个字节账本是后面所有排队与预算实验的共同基准。''',
'''第一项缺陷是帧级脆弱性。左上的命题很直接：如果每个片独立以 p 的概率擦除，那么一帧成功必须连续通过 N 次保留事件，因此成功率是一个减 p 的 N 次方，坏帧率是它的补集。有效 FPS 则是输入二十帧乘成功比例。
请看左表的百分之二这一行。显式 N 等于三十七，理论坏帧率是百分之五十二点六五，实际执行一千帧的擦除和 JPEG 解码后，坏帧率是百分之五十四点五，有效帧率只剩九点一。右图左半的不同 N 理论曲线说明，图像越大、片越多，全片齐备的要求就越脆弱；右半把这种放大直接换成有效帧率。
这里还保留 N 等于三十四的内核片条件模型。比较它与三十七片时，丢失事件的单位要说清楚；不能因为默认应用只有一包就认为无线只有一次丢失机会。有限样本也不会与公式逐点完全重合。我们要证明的是分片数量与全片成功要求之间的机制，而不是人为把点调到理论曲线上。解决方向是让擦除在应用层可见，并增加预算可承受的恢复能力。''',
'''第二项缺陷是微突发，关键是区分平均负载和瞬时积压。视频平均八点二八四兆，加上控制流零点七三六兆，总负载只有物理十兆的百分之九十点二。但每五十毫秒到来时，三十七个视频片瞬间集中入队，仍会产生五十一点八四千字节的尖峰。
先看低负载理论。单帧线上字节乘八、除十兆，得到排空时间四十一点四二一毫秒。让一个很轻的控制探针在帧周期内均匀到达，等待过程就是三角形面积除周期，因此均值为十七点一五七毫秒。二十万个相位探针与这个积分值吻合，验证了调度模型。
然后保留真正的压力控制流：六十四字节载荷，加二十八字节 UDP 和 IPv4，按一千赫兹进入共享队列。控制流自身也消耗带宽，均值因此上升到十八点五零二毫秒，P99 达到四十点九四九，最大四十一点三七八。右图锯齿与等待分布说明，一个很小的告警包也会遭遇帧尺度阻塞。表中的值是纯排队时间，传播五毫秒单独计入。下一步就分别控制到达突发和服务次序。''',
'''整体思路是三个可拆分验证的模块，请沿原生图形从左到右看。模块 A 在发送端使用帧内步进，把原本挤在一起的分片按固定时间间隔注入网络。它不减少视频总字节，改变的是到达时间分布，直接目标是压低缓冲工作量峰值。
模块 B 在可控瓶颈出口区分高低队列。控制进入高优队列，视频进入低优队列。网卡空闲时先选高优，但已经开始发送的视频包继续完成，这就是非抢占。它不删除排队的视频，也不减少累计工作量，直接目标是缩短高优流等待。
模块 C 在编解码端联合分配总包槽。JPEG 质量决定源片数，组长决定 XOR 冗余数；如果需要更多保护，就先减少源编码字节，为校验腾出预算。接收端利用源片和 XF 校验恢复缺失片。
下方闭环表示后续要反馈丢包状态。本轮首先使用理想估计来隔离分配机制。三个模块分别回答何时到达、谁先服务、总共发送多少，因此可以在同一基准下做正交消融。只开优先级不应凭空抹去突发，单独加校验也不应绕开预算。''',
'''先推导优先级。看右上微观时序：当高优包到达时，视频第 k 片已经进入物理序列化过程，我们不打断它。等它完成后，控制包立即排到后面的视频片之前。因此，控制不再等整帧，只等待当前一个在服片的剩余时间。
满长视频包是一千四百二十八字节，十兆链路上服务时间是一点一四二四毫秒。没有先行高优积压时，这就是等待上界。一般式必须再加上已经排在前面的高优服务时间；严格优先级不是在任意高优超载情况下都保证一点一四毫秒。
左下给出更细的低负载期望。均匀探针落到第 i 个片服务区间时，要对剩余服务时间积分，得到服务时间平方和除二倍帧周期。短尾也按真实服务时间计入，理论为零点四七零六九五毫秒，二十万相位探针为零点四七零六九四。
再看右下同样两千个控制到达的实测表。FIFO 的 P99 是四十点九四九，优先级降到一点一二六，下降百分之九十七点二五。最大值一点一三九也在本次样本的单片界之下。收益来自服务次序改变，下一页会说明为什么它不能单独解决峰值积压。''',
'''步进机制控制的是片间间隔。设帧周期 T、分片数 N，占空比 alpha，则相邻入队间隔为 alpha T 除 N。积压用字节计量，所以链路必须换成字节每秒的 C_B。每片到达前，先扣掉间隔里能发送的字节；扣到零就停止，再加本片长度，这就是左上的 Lindley 递推。
这里保留了真实末片三百六十八字节。低 alpha 下，第 36 个满长片后的工作量可以大于最后短片到达后的工作量，因此只代入末包的快捷式会低估峰值。右表同时列出快捷值、精确视频递推和保留控制流后的离散事件结果。
再看阈值。纯视频要求每个满长片服务结束后下一片才到，因此得到 alpha 至少零点八四五四。这时只剩单片在服占用。但混入每秒九万二千字节控制流，可供视频使用的平均字节速率降低，流体边界右移到零点九一二五。
右表最重要的是零点八五和零点九二两行。零点八五的纯视频峰值只有一点四二八千字节，保留控制压力后却是四点九二七；跨过混合边界的零点九二约一点五二零。这个差异来自保留短尾、控制负载和离散相位，不能为了好看而套用单流数值。''',
'''这一页把两种机制合起来做消融。上方左图是二百毫秒工作量轨迹，基线不断出现五十一点八四千字节尖峰；步进逐步把它压低。中图比较控制等待 ECDF，严格优先级将分布推向一点几毫秒的尺度。右图显示纯视频与混合控制流的临界 alpha 并不相同。
下方左侧是核心不变量：相同到达字节进入一个持续工作的固定速率服务器，只改变选择哪一个包先发送，不改变累计未完成工作量。因此 S1 突发 FIFO 与 S3 突发优先级的峰值应当相同。如果仿真声称只开优先级就把总积压抹掉，需要检查是否漏掉视频、丢包或错误截断了仿真。
请对照右侧五行。S1 的峰值五十一点八四，P99 四十点九四九；S2 只用零点八五步进，峰值降到四点九二七，P99 仍有三点五九八；S3 只加优先级，峰值不变，但 P99 到一点一二六；S4 两者结合，同时获得两个收益。零点九二扩展把峰值进一步压到一点五二零。
这里的正交，是指它们分别直接影响到达工作量和高优服务顺序，并不是所有网络条件下都数学独立。增大 alpha 也会推迟视频末片完成，本次零点九五方案最大完成约四十六点五七毫秒，仍在五十毫秒周期内。实际链路容量波动后，仍需要截止时间与有限队列测试。''',
'''接着处理擦除。左上是原生字节格绘制的 XF 校验头，实际格式为 !2sIHHHHIH，正好二十字节。它记录帧号、源片总数、组首序号、实际组长、对齐片长、原帧字节数和配置组长。原始长度让接收端在恢复末片后准确去掉补零，恢复不需要偷偷读取原始缺失数据。
组内每个源片右补零到一千三百八十字节，再按位异或产生一个校验。源片全到时，校验丢了也没关系；若恰缺一个源片且校验收到，就异或还原；同组两片以上擦除则失败。把这两个成功事件相加，得到单组的紧凑公式。整帧需要所有组成功，因此对各组相乘，末组按真实 g_m 处理。
右表来自三万六千帧实际字节恢复和成功帧 OpenCV 解码。百分之二这一行，同批次无 FEC 坏帧率五十一点九，G4 降到三点九，对应九点六二提高到十九点二二帧。G8 校验五片，G6 七片，G4 十片，保护能力越强，冗余也越大。五百三十一项边界检查验证了短尾、单擦除、跨组擦除与混帧拒绝，下一页讨论这些冗余从哪里获得带宽。''',
'''直接给高质量源流加 FEC 并不免费。先看左侧真实 JPEG 标定：同一张五百一十二乘三百八十四高频纹理原图，质量五十五时五万字节，需要三十七片；降到三十时约两万七千九百字节，只需要二十一片。这个特定原图的 PSNR 降低约零点二一二分贝，但字节减少百分之四十四点二，给冗余留下了空间。
右上是静态陷阱。保持三十七源片，再加十个 G4 校验，一共四十七包，相对三十七包槽超出百分之二十七点零三。算上真实线上头部后，视频十点五六九兆，再加控制零点七三六兆，已经超过十兆物理链路。
实验用显式独立预算稀释模型表示超额，p_c 等于一个减三十七除总包数。百分之二无线丢包叠加这个惩罚后，静态方案只有零点七帧；如果没有拥塞惩罚，它理论上其实能交付十九点三一帧，所以问题在于超预算，不能说 XOR 编码无效。
右下优化先筛掉 N 加 K 超过三十七的候选，再最大化真实标定 PSNR 乘理论交付率。无 FEC 作为 K 等于零的候选保留，不需要在零丢包时强行浪费冗余。这是离散源编码与信道冗余的联合资源分配。''',
'''这一页汇总 Round 3 的两部分，共七万五千帧。左图先核对 XOR 理论与真实字节恢复，中图再把预算约束放进三策略对照。蓝色基线随无线丢包迅速下降；静态 FEC 的橙色曲线受到超预算惩罚；绿色自适应减少源字节，用预算内冗余保持较高交付。
请看下方表，所有 FPS 单元格采用理论斜杠实测。S1 与 S2 的视频码率固定在八点二八四和十点五六九兆，右侧给出自适应的质量、组长、源片加校验、线上码率和质量效用。无丢包时，自适应保留 Q55、三十七源片、不加校验；百分之一时选择 Q40、二十七源片加七校验。
百分之二这一行选择 Q30、G4，二十一源片加六校验，共二十七包，视频码率五点九九七兆，实测十九点七帧。对照基线九点三八与静态零点七，收益很清楚。到百分之五，自适应十八点零八，对照二点七二，约为六点六倍；百分之十仍有十二点八八，但已经明显下降，因此不能概括成全程满帧率。
效用列是 PSNR 分贝值乘交付比例的指定评分，不是标准视频整体 PSNR。并且 Q30 只用了二十七包，不是把预算恰好用满。这来自离散候选集和目标函数；更密质量档、更强编码、真实估计误差都可能改变最优轨迹。接下来集中说明外推边界和集成路线。''',
'''最后集中讨论工程边界，避免把模型结果扩大成部署指标。左上是保活与容量条件。客户端八秒心跳、服务器三十秒 TTL，能否容忍连续丢失还取决于最短 NAT 映射时间与抖动裕量。单中继复制 M 路视频，出口约为 M 乘单路码率；一吉比特的理想计算约一百二十路。K 叉树可以增加叶子数，但每个中继仍需承担分叉出口，仓库尚未实现级联。
左下把假设一次说清：排队实验是无限缓冲确定性离散事件模型；丢包是独立擦除，预算惩罚是独立稀释；丢包估计理想等于真值；质量只标定一张合成原图。Pacer、双队列、XF 与分配器已在实验脚本验证，现有生产入口尚未整合这些机制。
右侧四步是真实集成顺序。先做 VR 与 XF 协商和截止时间回收；再将 Pacer 接到发送端，把有界优先级队列放在可控制的中继出口。应用优先级不能自动重排外部路由器中已积压的 FIFO。第三步用网络命名空间、限速与三十包有限队列记录真实溢出和时延，再转向 Wi-Fi 或蜂窝网络。最后用滑动窗口和 EWMA 闭环估计，检验迟滞、误估及振荡。''',
'''总结四点：显式 MTU 分片提供可寻址恢复边界；非抢占优先级把控制等待缩到单片尺度；帧内步进削减瞬时积压；XOR 与 JPEG 质量共用预算，提高弱网交付率。证据包括十万两千帧、两万六千个控制包，以及独立理论和边界检查。后续重点是有限队列、真实链路和反馈闭环。谢谢老师，欢迎提问。'''
]

QA=[
('为什么不用 TCP，默认 60000 B 又有什么问题？','UDP 使帧边界、过期丢弃和应用恢复可控；可靠事务仍使用 HTTP/SDK。默认 60000 是应用数据报上限，50 kB JPEG 只有一个应用包，标准 IPv4 MTU1500 且允许分片时条件推算为 34 个内核片。显式 1400 数据报让 37 个源片可寻址。TCP 并非不能用于媒体，后续可以在同预算和截止期下公平对比。'),
('Priority 和 Pacing 为什么都要有？1.1424 ms 是否绝对上限？','Priority 改服务次序，在持续工作的同输入链路上不改变总工作量；Pacing 改进入队列的时刻，因此能削峰。只有无先行高优积压时，控制等待受当前单视频片剩余服务界限制；一般式还要加先行高优服务量。本实验最大值 1.139 ms 不代表任意高优流超载条件下的保证。'),
('为什么 α=0.85 还有 4.927 kB，不是小于 2 kB？','0.8454 是纯视频的片间服务阈值，仍有在服包。加入 0.736 Mbps 控制压力后，视频可用平均容量下降，流体边界移到约 0.9125。真实短尾递推和同一到达样本给出 α.85 为 4.927 kB，α.92 为 1.520 kB。低 α 下第 36 片可能比短尾后更高，因此不能只看末包快捷式。'),
('XOR 与 Reed–Solomon 有什么区别？为什么静态 FEC 反而 0.70 fps？','本方案每组一个校验，只能恢复每组一个源擦除，计算简单；多校验 RS 可恢复更多擦除，但运算、元数据和验证成本更高。静态 G4 使 37+10=47 包超出 37 槽，指定 IID 预算稀释模型加入 21.28% 额外擦除；无线 2% 时合成为约 22.85%。无惩罚时静态理论可达 19.311 fps，因此不是 FEC 本身无效，也不是实网 Tail-Drop 测得 0.70。'),
('这些结果能代表真实眼镜弱网表现吗？PSNR 小降是否普遍成立？','目前证据是生产报文格式、真实 JPEG 重编码/字节恢复与确定性排队/独立擦除实验。没有测完整编码到 HUD 的真实端到端时延；单合成图、理想估计与无限缓冲限制外推。PSNR×交付率是效用分数，不是视频整体 PSNR。下一步需要有限队列、自然视频、相关突发丢包与实机 Wi-Fi/4G/BLE。')]

def timefmt(s):return f'{s//60:02d}:{s%60:02d}'
def write_script(prs):
    assert len(SPEECH)==len(PAGES)==14 and sum(DURATIONS)==1200
    out=['# AIGlass AR 弱网通信机制研究 20 分钟逐页讲稿','',
         '正文严格对应 14 页；00:00–02:00 为封面与系统背景，02:00–20:00 聚焦通信机制。附录与答辩不计入 20 分钟。','',
         '数据口径：Round 1–3 冻结结果；seed=20261111。总帧数 27000+36000+39000=102000，调度控制包 13×2000=26000。','']
    t=0
    for i,(page,dur,speech) in enumerate(zip(PAGES,DURATIONS,SPEECH),1):
        end=t+dur
        out.extend([f'## 第 {i} 页 {page["title"]}','',f'**时间节点：{timefmt(t)}–{timefmt(end)}；用时 {dur/60:.1f} 分钟。**','',speech,''])
        # Rehearsal cue ties the spoken explanation to evidence, not to a text wall.
        source='仓库 protocol.py、relay_server.py、brain_api.py、versions/v1.1_watch' if i<=3 else 'experiments/round1_summary.json' if i<=5 else 'experiments/round2_summary.json' if i<=9 else 'experiments/round3_summary.json' if i<=12 else '仓库源码与 Round 1–3 结果'
        prs.slides[i-1].notes_slide.notes_text_frame.text=f'第 {i}/14 页｜{timefmt(t)}–{timefmt(end)}｜{dur/60:.1f} 分钟\n\n{speech}\n\n数据来源：{source}'
        t=end
    out.extend(['# 核心答辩 Q&A',''])
    for i,(q,a) in enumerate(QA,1):out.extend([f'## Q{i} {q}','',a,''])
    out.extend(['# 备查数据 不计入演讲时间','',
                'PPT 遵守每表不超过 7 条数据记录。以下保留全量数值用于老师追问，不在页内压缩字号。','',
                '## 完整 13 组调度统计','',
                '|方案|Peak kB|Mean ms|P50 ms|P95 ms|P99 ms|Max ms|SD ms|',
                '|---|---:|---:|---:|---:|---:|---:|---:|'])
    for n,s in S.items():out.append('|'+n+'|'+'|'.join(f'{s[k]:.6f}' for k in ['peak_buffer_kB','mean_ms','p50_ms','p95_ms','p99_ms','max_ms','jitter_sd_ms'])+'|')
    out+=['','## JPEG 全档率失真标定','','|Q|JPEG B|N|Wire B|Mbps|PSNR dB|','|---:|---:|---:|---:|---:|---:|']
    for r in CAL:out.append(f"|{r['quality']}|{r['jpeg_bytes']}|{r['N']}|{r['source_wire_bytes']}|{r['source_wire_mbps']:.5f}|{r['psnr_db']:.6f}|")
    out+=['','## 实验 3A 完整对照','','|p|G|K|理论 FLR|实测 FLR|有效 FPS|95% Wilson FLR CI|','|---:|---:|---:|---:|---:|---:|---|']
    for r in A:out.append(f"|{r['p']:.1%}|{r['G']}|{r['K']}|{r['theory_flr']:.3%}|{r['measured_flr']:.3%}|{r['effective_fps']:.2f}|[{r['ci95_low']:.3%}, {r['ci95_high']:.3%}]|")
    out+=['','## 实验 3B 全策略账本','','|p|策略|Q/G|N+K|Mbps|无惩罚理论 FPS|含惩罚实测 FPS|质量效用|','|---:|---|---|---|---:|---:|---:|---:|']
    for r in B:out.append(f"|{r['wireless_p']:.1%}|{r['strategy']}|{r['quality']}/{r['G'] or '无'}|{r['N']}+{r['K']}|{r['offered_wire_mbps']:.5f}|{r['theory_fps_without_congestion_penalty']:.4f}|{r['effective_fps']:.2f}|{r['measured_reward_db_times_delivery']:.5f}|")
    out+=['','## 部署核验顺序','','1. 生产配置默认 15 fps；20 fps 和显式 max_datagram=1400 属于研究配置。',
          '2. XF 20 B 实际结构 !2sIHHHHIH；多一个 H 的草案为 22 B，不用于本稿。',
          '3. tc/netns 的队列部署需结合实际出口接口和 qdisc 层级。netem 的包数 limit 与排队策略须单独核验，不能把简单命令当作已完成 Tail-Drop 实验。',
          '4. 出口优先级应部署在可控瓶颈；仅发送进程设优先级无法重排外部路由器已有积压。',
          '5. 使用单调时钟安排步进；跨机单向时延要同步时钟。记录编码、传输、恢复、HUD 各阶段耗时。','',
          '## 收敛和有效性备查','',
          '35/36 个 Round 3A 理论点位于逐点 95% Wilson 区间；不是全点完美重合或多重比较校正后的整体置信声明。',
          '531 项自检：133 单擦除、377 同组双擦除、6 跨组/全校验擦除、6 短尾/零值、8 概率枚举、1 混帧拒绝。',
          '20 万相位探针用于低负载积分对标，不计入 26000 个控制压力样本；两者不是同一统计负载。','']
    SCRIPT.write_text('\n'.join(out),'utf-8')

def office_qa(output):
    """Render with installed PowerPoint; preserve any user-open presentations."""
    PREVIEW.mkdir(parents=True,exist_ok=True)
    ps=WORK/'render_and_check.ps1'
    code=r'''$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
$app=New-Object -ComObject PowerPoint.Application
$before=$app.Presentations.Count
$pres=$null
try {
 $pres=$app.Presentations.Open('__PPT__',$true,$false,$false)
 $pres.Export('__PREVIEW__','PNG',1920,1080)
 $issues=@()
 for($i=1;$i -le $pres.Slides.Count;$i++){
  foreach($sh in $pres.Slides.Item($i).Shapes){
   if($sh.HasTextFrame -eq -1 -and $sh.TextFrame.HasText -eq -1){
    $bh=$sh.TextFrame2.TextRange.BoundHeight;$bw=$sh.TextFrame2.TextRange.BoundWidth
    $ah=$sh.Height-$sh.TextFrame2.MarginTop-$sh.TextFrame2.MarginBottom
    $aw=$sh.Width-$sh.TextFrame2.MarginLeft-$sh.TextFrame2.MarginRight
    if($bh -gt $ah+1.0 -or $bw -gt $aw+1.0){$issues+=@{page=$i;name=$sh.Name;text=$sh.TextFrame.TextRange.Text;bound_h=$bh;avail_h=$ah;bound_w=$bw;avail_w=$aw}}
   }
   if($sh.HasTable -eq -1){
    for($r=1;$r -le $sh.Table.Rows.Count;$r++){
     for($c=1;$c -le $sh.Table.Columns.Count;$c++){
      $cs=$sh.Table.Cell($r,$c).Shape
      $bh=$cs.TextFrame2.TextRange.BoundHeight;$bw=$cs.TextFrame2.TextRange.BoundWidth
      $ah=$cs.Height-$cs.TextFrame2.MarginTop-$cs.TextFrame2.MarginBottom
      $aw=$cs.Width-$cs.TextFrame2.MarginLeft-$cs.TextFrame2.MarginRight
      if($bh -gt $ah+1.0 -or $bw -gt $aw+1.0){$issues+=@{page=$i;name="table $r,$c";text=$cs.TextFrame.TextRange.Text;bound_h=$bh;avail_h=$ah;bound_w=$bw;avail_w=$aw}}
     }
    }
   }
  }
 }
 @{slides=$pres.Slides.Count;issues=$issues;overflow_count=$issues.Count;render_pixels=@(1920,1080)} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath '__QA__' -Encoding utf8
}finally{
 if($null -ne $pres){$pres.Close()}
 if($before -eq 0){$app.Quit()}
 [Runtime.InteropServices.Marshal]::ReleaseComObject($app) | Out-Null
}
'''
    for key,val in [('__PPT__',output),('__PREVIEW__',PREVIEW),('__QA__',WORK/'office_qa.json')]:code=code.replace(key,str(val).replace("'","''"))
    ps.write_text(code,'utf-8-sig')
    subprocess.run(['powershell','-NoProfile','-NonInteractive','-File',str(ps)],check=True,timeout=150)
    result=json.loads((WORK/'office_qa.json').read_text('utf-8-sig'))
    return result

FORMULAS_BY_KEY={}
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--skip-office-qa',action='store_true');args=parser.parse_args()
    ASSETS.mkdir(parents=True,exist_ok=True)
    for key,lines in FORM.items():FORMULAS_BY_KEY[key]=render_latex_to_png(lines,ASSETS/f'{key}.png')
    assert struct.calcsize('!2sIHHHHIH')==20
    assert R3['parameters']['parity_header_format']=='!2sIHHHHIH'
    assert sum(DURATIONS)==1200 and sum(DURATIONS[:2])==120
    prs=Presentation();prs.slide_width=emu(W);prs.slide_height=emu(H)
    prs.core_properties.title='AIGlass AR弱网通信机制研究 20分钟精炼学术版'
    prs.core_properties.subject='Packet Pacing / Non-preemptive Priority / Block XOR FEC / Joint Rate Allocation'
    prs.core_properties.author='AIGlass课程设计项目组'
    build(prs);write_script(prs);report=validate(prs);prs.save(PPT)
    # Check actual embedded binary images and readable evidence after packaging.
    with zipfile.ZipFile(PPT) as z:
        medias=[z.read(n) for n in z.namelist() if n.startswith('ppt/media/')]
        hashes={hashlib.sha256(b).hexdigest() for b in medias}
        assert all(i['sha256'] in hashes for i in IMAGES)
    if not args.skip_office_qa:
        report['office_qa']=office_qa(PPT)
        (WORK/'validation.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf-8')
        assert report['office_qa']['overflow_count']==0,report['office_qa']['issues']
    print(json.dumps({'pptx':str(PPT),'script':str(SCRIPT),'slides':14,'minutes':20,'formula_max_in':max(f['height_in'] for f in FORMULAS),'table_max_data_rows':max(t['data_rows'] for t in TABLES),'bounds_errors':len(report['bounds_errors']),'overlaps':len(report['unintended_content_overlaps']),'office_overflow':report.get('office_qa',{}).get('overflow_count')},ensure_ascii=False,indent=2))

if __name__=='__main__':main()
