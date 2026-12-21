"""A 24-slide, 20-minute teaching talk, built from frozen experiment results.

Run with python experiments/build_clean_narrative_slides.py.
The packet diagrams and all explanatory diagrams remain editable in PowerPoint.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys

deps = Path(os.environ.get('LOCALAPPDATA', '')) / 'Temp/aiglass_report_deps'
if deps.exists():
    sys.path.insert(0, str(deps))
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_CONNECTOR
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.xmlchemy import OxmlElement
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / 'experiments'
WORK = EXP / 'clean_narrative'
ASSETS = WORK / 'assets'
PPT = ROOT / 'AIGlass_智能眼镜弱网通信答辩.pptx'
MD = ROOT / '汇报讲稿_20分钟自然讲述版.md'
W, H = 13.333, 7.5
PALETTE = dict(bg='F8FAFC', ink='1E293B', muted='64748B', soft='94A3B8',
               teal='0F766E', mint='E6F4F1', coral='D9534F', pink='FDEDEC',
               white='FFFFFF', line='CBD5E1', night='081226', cyan='72D5D0')
PAGES, ELEMENTS, FORMULAS, TABLES, FIGURES = [], [], [], [], []
SECONDS = [30,50,45,50,50,45,55,50,50,45,55,45,60,50,60,65,55,55,60,65,45,60,35,20]
assert sum(SECONDS) == 1200


def read_csv(name):
    with (EXP / name).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


R1 = read_csv('round1_fragility_summary.csv')
R2 = {r['scheme']: r for r in read_csv('round2_scheme_metrics.csv')}
R3A = read_csv('round3_3a_summary.csv')
R3B = read_csv('round3_3b_summary.csv')
CAL = read_csv('round3_source_calibration.csv')


def point(rows, **matches):
    def match(row):
        for k, v in matches.items():
            if isinstance(v, (float, int)):
                if abs(float(row[k]) - v) > 1e-8:
                    return False
            elif row[k] != v:
                return False
        return True
    found = [r for r in rows if match(r)]
    assert len(found) == 1, matches
    return found[0]


def color(s):
    return RGBColor.from_string(PALETTE.get(s, s))


def record(sl, sh, role, group=''):
    sh.name = f'{role}_{len(sl.shapes):03d}'
    ELEMENTS.append(dict(page=len(PAGES), shape=sh, role=role, group=group))
    return sh


def box(sl, x, y, w, h, fill='white', border='line', radius=True, role='container', group=''):
    sh = sl.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE,
                             Inches(x), Inches(y), Inches(w), Inches(h))
    if radius:
        sh.adjustments[0] = .12
    sh.fill.solid(); sh.fill.fore_color.rgb = color(fill)
    if border:
        sh.line.color.rgb = color(border); sh.line.width = Pt(1)
    else:
        sh.line.fill.background()
    sh._element.spPr.append(OxmlElement('a:effectLst'))
    return record(sl, sh, role, group)


def txt(sl, value, x, y, w, h, size=16, bold=False, ink='ink', align=PP_ALIGN.LEFT,
        font='Microsoft YaHei', group='', role='text'):
    sh = sl.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = sh.text_frame; tf.clear(); tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    for i, line in enumerate(str(value).split('\n')):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align; p.space_before = p.space_after = Pt(0); p.line_spacing = 1.18
        for chunk in re.split(r'([\x00-\x7f]+)', line):
            if not chunk:
                continue
            r = p.add_run(); r.text = chunk
            r.font.name = ('Consolas' if font == 'Consolas' else 'Calibri') if chunk.isascii() else font
            r.font.size = Pt(size); r.font.bold = bold; r.font.color.rgb = color(ink)
            ea = OxmlElement('a:ea'); ea.set('typeface', font); r._r.get_or_add_rPr().append(ea)
    return record(sl, sh, role, group)


def rule(sl, x1, y1, x2, y2, ink='line', width=1.4, arrow=False, group=''):
    sh = sl.shapes.add_connector(MSO_CONNECTOR.STRAIGHT,
                                Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    sh.line.color.rgb = color(ink); sh.line.width = Pt(width)
    sh._element.spPr.append(OxmlElement('a:effectLst'))
    if arrow:
        end = OxmlElement('a:tailEnd'); end.set('type', 'triangle')
        sh._element.spPr.get_or_add_ln().append(end)
    return record(sl, sh, 'connector', group)


def circle(sl, x, y, d, fill='teal', border=None, group=''):
    sh = sl.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x), Inches(y), Inches(d), Inches(d))
    sh.fill.solid(); sh.fill.fore_color.rgb = color(fill)
    if border:
        sh.line.color.rgb = color(border)
    else:
        sh.line.fill.background()
    sh._element.spPr.append(OxmlElement('a:effectLst'))
    return record(sl, sh, 'diagram', group)


def page(prs, title, subtitle):
    sl = prs.slides.add_slide(prs.slide_layouts[6])
    PAGES.append(dict(title=title, subtitle=subtitle))
    sl.background.fill.solid(); sl.background.fill.fore_color.rgb = color('bg')
    txt(sl, title, .75, .55, 11.05, .46, 25.5, True, role='header')
    txt(sl, subtitle, .75, 1.14, 11.77, .51, 14.5, ink='muted', role='header')
    txt(sl, f'{len(PAGES):02d}', 12.10, .55, .48, .40, 20, True, 'soft', PP_ALIGN.RIGHT, role='page')
    return sl


def takeaway(sl, text, fill='mint', ink='teal'):
    box(sl, .75, 6.69, 11.83, .48, fill, None)
    txt(sl, text, .96, 6.80, 11.39, .25, 13.5, True, ink)


def card(sl, title, body, x, y, w, h, fill='white', ink='ink', body_size=15):
    box(sl, x, y, w, h, fill)
    title_size=14 if w<2.1 else 18
    compact=h<1.5
    title_y=.16 if compact else .20
    body_y=.64 if compact else .81
    txt(sl, title, x+.22, y+title_y, w-.44, .38, title_size, True, ink)
    txt(sl, body, x+.22, y+body_y, w-.44, h-body_y-.15, body_size, ink='muted')


def metric(sl, label, value, detail, x, y, w, h, ink='teal'):
    box(sl, x, y, w, h)
    txt(sl, label, x+.22, y+.18, w-.44, .32, 14.5, True, 'muted')
    txt(sl, value, x+.22, y+.62, w-.44, .60, 31, True, ink)
    txt(sl, detail, x+.22, y+h-.38, w-.44, .26, 12.5, ink='muted')


def packet_row(sl, x, y, n=37, w=9.25, h=.47, missing=None, ink='coral', group='packettrain'):
    gap=.045; unit=(w-gap*(n-1))/n
    for i in range(n):
        sh=box(sl,x+i*(unit+gap),y,unit,h,'pink' if i==missing else ink,
               ink if i==missing else None, radius=False, role='diagram', group=group)
        if i==missing:
            rule(sl,x+i*(unit+gap)+.04,y+.08,x+(i+1)*unit+i*gap-.04,y+h-.08,'coral',2,group=group)
            rule(sl,x+i*(unit+gap)+.04,y+h-.08,x+(i+1)*unit+i*gap-.04,y+.08,'coral',2,group=group)
    return unit


def packet_header(sl, fields, x, y, w=11.5, h=.66, short=False):
    assert sum(n for _,n in fields)==20
    u=w/20; offset=0; g=f'packetheader{len(PAGES)}'
    for i in range(20):
        txt(sl,str(i),x+i*u,y-.29,u,.20,10,ink='muted',align=PP_ALIGN.CENTER,group=g)
    for index,(label,n) in enumerate(fields):
        ww=n*u
        box(sl,x+offset*u,y,ww,h,'mint' if index%2==0 else 'white','line',False,role='diagram',group=g)
        txt(sl,label,x+offset*u+.03,y+.17,ww-.06,.31,11.5 if short else 13,True,
            'teal' if index%2==0 else 'ink',PP_ALIGN.CENTER,group=g)
        offset+=n


def render_formula(latex, path):
    """14pt mathtext on transparent 300dpi canvas; never enlarge to box width."""
    with plt.rc_context({'mathtext.fontset':'cm','font.family':'serif'}):
        fig=plt.figure(figsize=(12,1),dpi=300)
        fig.text(0,0,'$'+latex+'$',fontsize=14,color='#1E293B')
        buf=io.BytesIO()
        fig.savefig(buf,dpi=300,transparent=True,bbox_inches='tight',pad_inches=.04)
        plt.close(fig)
    raw=Image.open(buf).convert('RGBA')
    ink=raw.crop(raw.getchannel('A').getbbox())
    pad=12; target=max(150,ink.height+2*pad)
    im=Image.new('RGBA',(ink.width+2*pad,target),(0,0,0,0))
    im.alpha_composite(ink,(pad,(target-ink.height)//2));im.save(path,dpi=(300,300))
    return im.size


def formula(sl, key, latex, x, y, w, height=.48):
    path=ASSETS/f'formula_{key}.png'
    iw,ih=render_formula(latex,path)
    hh=min(height,.60); ww=hh*iw/ih
    # Keep transparent margins rather than stretch the expression to its box.
    if ww>w:
        hh*=w/ww;ww=w
    if hh<.40:
        raise ValueError(f'Formula {key} is too wide for readable placement: {ww}, {hh}')
    sh=sl.shapes.add_picture(str(path), Inches(x+(w-ww)/2), Inches(y), height=Inches(hh))
    record(sl,sh,'formula',key)
    FORMULAS.append(dict(page=len(PAGES),key=key,pixels=[iw,ih],height_in=hh,width_in=ww))
    return sh


def style_three_line_table(t):
    """Quiet header rule + final rule; no verticals, grid, or banding."""
    for ri,row in enumerate(t.rows):
        for cell in row.cells:
            cell.fill.solid();cell.fill.fore_color.rgb=color('white')
            pr=cell._tc.get_or_add_tcPr()
            for el in list(pr):
                if el.tag in {qn('a:'+s) for s in ['lnL','lnR','lnT','lnB','lnTlToBr','lnBlToTr']}:
                    pr.remove(el)
            for j,side in enumerate(['L','R','T','B']):
                ln=OxmlElement('a:ln'+side);ln.set('cap','flat');ln.set('cmpd','sng');ln.set('algn','ctr')
                keep=side=='B' and ri in (0,len(t.rows)-1)
                ln.set('w',str(round((1.5 if ri==0 else .8)*12700)) if keep else '0')
                if keep:
                    f=OxmlElement('a:solidFill');rgb=OxmlElement('a:srgbClr');rgb.set('val',PALETTE['ink' if ri==0 else 'line']);f.append(rgb);ln.append(f)
                    d=OxmlElement('a:prstDash');d.set('val','solid');ln.append(d)
                else:
                    ln.append(OxmlElement('a:noFill'))
                pr.insert(j,ln)
    pr=t._tbl.tblPr
    for k in ['firstRow','lastRow','firstCol','lastCol','bandRow','bandCol']:
        pr.set(k,'0')
    for child in list(pr):
        if child.tag==qn('a:tableStyleId'):pr.remove(child)


def table(sl, heads, rows, x, y, w, h, widths=None, green=(), red=(), size=13):
    assert len(rows)<=6
    sh=sl.shapes.add_table(len(rows)+1,len(heads),Inches(x),Inches(y),Inches(w),Inches(h))
    t=sh.table;style_three_line_table(t)
    if widths:
        assert abs(sum(widths)-w)<.01
        for col,width in zip(t.columns,widths):col.width=Inches(width)
    for ri,values in enumerate([heads]+rows):
        for ci,value in enumerate(values):
            cell=t.cell(ri,ci);cell.margin_left=cell.margin_right=Inches(.09)
            cell.margin_top=cell.margin_bottom=Inches(.06);cell.vertical_anchor=MSO_ANCHOR.MIDDLE
            tf=cell.text_frame;tf.clear();tf.word_wrap=True
            highlight=ri-1 in green or ri-1 in red
            if ri-1 in green:cell.fill.fore_color.rgb=color('mint')
            elif ri-1 in red:cell.fill.fore_color.rgb=color('pink')
            for pi,ln in enumerate(str(value).split('\n')):
                p=tf.paragraphs[0] if pi==0 else tf.add_paragraph()
                p.alignment=PP_ALIGN.LEFT if ci==0 else PP_ALIGN.CENTER
                p.space_before=p.space_after=Pt(0);p.line_spacing=1.12
                r=p.add_run();r.text=ln;r.font.name='Calibri';r.font.size=Pt(size)
                r.font.bold=ri==0 or highlight
                r.font.color.rgb=color('teal' if ri-1 in green else 'coral' if ri-1 in red else 'ink')
                ea=OxmlElement('a:ea');ea.set('typeface','Microsoft YaHei');r._r.get_or_add_rPr().append(ea)
    record(sl,sh,'table')
    TABLES.append(dict(page=len(PAGES),shape=sh,data_rows=len(rows)))
    return sh


def figure(sl, name, x, y, w, h):
    path=EXP/name;im=Image.open(path);iw,ih=im.size
    scale=min(w/iw,h/ih);ww,hh=iw*scale,ih*scale
    box(sl,x,y,w,h,'white','line')
    sh=sl.shapes.add_picture(str(path), Inches(x+(w-ww)/2), Inches(y+(h-hh)/2),width=Inches(ww),height=Inches(hh))
    record(sl,sh,'figure',name)
    FIGURES.append(dict(page=len(PAGES),path=str(path),pixels=[iw,ih],width_in=ww,height_in=hh,
                        sha256=hashlib.sha256(path.read_bytes()).hexdigest()))


def glasses(sl,x,y,w=1.4,ink='teal'):
    # Native editable spectacle frame: two lenses, bridge, and temples.
    g=f'glasses{len(PAGES)}'
    for xx in [x,x+w*.55]:box(sl,xx,y,w*.45,w*.27,'mint',ink,group=g,role='diagram')
    rule(sl,x+w*.45,y+.10,x+w*.55,y+.10,ink,2,group=g)
    rule(sl,x,y+.03,x-w*.17,y-w*.11,ink,2,group=g)
    rule(sl,x+w,y+.03,x+w*1.17,y-w*.11,ink,2,group=g)


def cover_visual():
    """Procedural technical artwork: no stock photo or human portrait."""
    path=ASSETS/'cover_network.png'
    fig,ax=plt.subplots(figsize=(8.15,7.5),dpi=300)
    fig.patch.set_facecolor('#081226');ax.set_facecolor('#081226')
    ax.set_xlim(0,10);ax.set_ylim(0,9.2);ax.axis('off')
    rng=np.random.default_rng(20261111)
    pts=rng.uniform([.4,.45],[9.8,8.8],(55,2))
    for i,(x,y) in enumerate(pts):
        ds=np.linalg.norm(pts-pts[i],axis=1)
        for j in np.argsort(ds)[1:4]:
            if j>i:
                ax.plot([x,pts[j,0]],[y,pts[j,1]],color='#23456C',lw=.5,alpha=.6)
    ax.scatter(pts[:,0],pts[:,1],s=7,c='#45688B',alpha=.55)
    def glow(xs,ys,ink='#57D1CD',lw=1.5):
        for width,alpha in [(13,.022),(8,.045),(4,.10),(lw,.9)]:
            ax.plot(xs,ys,c=ink,lw=width,alpha=alpha,solid_capstyle='round')
    # Perspective glasses as the dominant foreground object.
    lens1=np.array([[1.35,4.35],[3.45,4.12],[3.67,3.23],[3.30,2.70],[1.65,2.92],[1.35,4.35]])
    lens2=np.array([[4.30,4.00],[6.75,3.75],[6.62,2.58],[6.08,2.20],[4.65,2.54],[4.30,4.00]])
    for lens in (lens1,lens2):glow(lens[:,0],lens[:,1],lw=2.2)
    glow([3.45,3.88,4.30],[4.12,4.20,4.00],lw=2.3)
    glow([1.35,2.20,4.48],[4.35,5.28,5.63],lw=2.2)
    glow([6.75,7.45,8.78],[3.75,4.50,4.82],lw=2.2)
    for xx,yy in [(2.5,3.55),(5.5,3.12)]:
        for k in range(3):
            ax.plot([xx-.50,xx+.25],[yy+.17*k,yy+.17*k-.09],c='#4BA5B1',lw=.7,alpha=.6)
    nodes=[(4.70,7.0),(8.20,6.55),(8.4,1.25)]
    paths=[([3.9,4.3,4.7],[4.55,6.0,7.0]),([4.7,6.6,8.2],[7,7.35,6.55]),([6.7,8,8.4],[3.1,2.45,1.25])]
    for xs,ys in paths:glow(xs,ys,lw=1.05)
    for x,y in nodes:
        ax.scatter([x],[y],s=650,facecolors='#0B2439',edgecolors='#2A7486',linewidths=1.1)
        ax.scatter([x],[y],s=65,c='#8DE7E0')
        ax.scatter([x],[y],s=1300,facecolors='none',edgecolors='#19455F',linewidths=.7)
    ax.text(4.70,7.72,'EDGE',ha='center',c='#8DA8BE',fontsize=10,fontfamily='DejaVu Sans')
    ax.text(8.20,7.27,'RELAY',ha='center',c='#8DA8BE',fontsize=10,fontfamily='DejaVu Sans')
    ax.text(8.4,.45,'COMMAND',ha='center',c='#8DA8BE',fontsize=10,fontfamily='DejaVu Sans')
    fig.subplots_adjust(left=0,right=1,bottom=0,top=1)
    fig.savefig(path,dpi=300,facecolor='#081226');plt.close(fig)
    return path


def build_pages():
    prs=Presentation();prs.slide_width=Inches(W);prs.slide_height=Inches(H)
    prs.core_properties.title='无线弱网下智能眼镜实时图传与遥测协同传输'
    prs.core_properties.subject='计算机网络与通信课程设计答辩'
    prs.core_properties.author='AIGlass 项目组'
    # 01 — cover, with full-bleed procedural network illustration.
    sl=prs.slides.add_slide(prs.slide_layouts[6]);PAGES.append(dict(title='无线弱网下智能眼镜实时图传与遥测协同传输',subtitle='帧内步进整形 · 非抢占优先级队列 · 预算内分组异或纠错'))
    sl.background.fill.solid();sl.background.fill.fore_color.rgb=color('night')
    sh=sl.shapes.add_picture(str(cover_visual()), Inches(5.18),0,width=Inches(8.153),height=Inches(7.5));record(sl,sh,'cover_art')
    txt(sl,'计算机网络与通信 / 课程设计答辩',.75,.70,4.6,.35,14,ink='cyan')
    txt(sl,'无线弱网下\n智能眼镜实时图传\n与遥测协同传输',.75,2.01,5.25,2.15,31,True,'white')
    txt(sl,'帧内步进整形\n非抢占优先级队列\n预算内分组异或纠错',.78,4.51,4.3,1.22,17,ink='cyan')
    txt(sl,'端边协同低时延抗丢包通信机制与实验验证',.78,6.35,5.3,.35,13,ink='A8B7CB')
    txt(sl,'汇报组长：____________   团队：____________',.78,6.92,5.8,.24,11,ink='A8B7CB')
    # 02 — application, no portrait.
    sl=page(prs,'户外救援与高危巡检，为什么需要智能眼镜？','双手留给现场操作，让指挥中心实时看到第一视角与生命体征。')
    boxes=[(.85,3.25,'现场智能眼镜','视频 + 心率 / 告警'),(5.05,2.9,'公网房间中继','跨网转发与远程协同'),(9.0,3.45,'远端指挥大屏','看现场 · 看状态 · 发指令')]
    for x,w,head,body in boxes:
        box(sl,x,2.15,w,1.65)
        txt(sl,head,x+.20,2.40,w-.4,.38,18,True,'teal',PP_ALIGN.CENTER)
        txt(sl,body,x+.15,3.10,w-.3,.28,13,ink='muted',align=PP_ALIGN.CENTER)
    rule(sl,4.20,2.97,4.90,2.97,'teal',2,True);rule(sl,8.05,2.97,8.85,2.97,'teal',2,True)
    txt(sl,'户外无线弱网',3.85,1.86,1.8,.23,12,ink='coral',align=PP_ALIGN.CENTER)
    for x,title,body in [(.85,'01  火场 / 山地搜救','第一视角回传\n心率异常及时告警'),(4.82,'02  高空电力巡检','解放双手操作\n远端专家辅助判断'),(8.79,'03  算力与功耗约束','低功耗端侧负责采集\n复杂推理交给边云')]:
        card(sl,title,body,x,4.28,3.66,1.95,body_size=15)
    takeaway(sl,'研究对象是共享弱网上的协同通信：既要看得见，也要告警来得及。')
    # 03 — heterogeneous traffic.
    sl=page(prs,'同一条上行链路，跑着三种脾气不同的数据','视频要吞吐，告警要及时，云端问答要完整可靠。')
    rows=[('实时视频','20 fps · 50 KB / 帧','8.28 Mbps','吞吐与新鲜度','coral','pink'),
          ('心率 / 紧急控制','GTP 心率报文 11 B','压力测试：64 B · 1 kHz','低尾时延','teal','mint'),
          ('云端视觉问答','按需触发的 HTTP 事务','请求 / 响应长度可变','完整交付与限流回退','ink','white')]
    for i,(head,desc,rate,qos,ink,fill) in enumerate(rows):
        yy=1.98+i*1.30;box(sl,.85,yy,11.6,1.03,fill)
        txt(sl,head,1.10,yy+.30,2.1,.35,18,True,ink)
        txt(sl,desc,3.40,yy+.24,3.0,.50,15,ink='ink')
        txt(sl,rate,6.70,yy+.24,2.8,.50,14,ink='muted')
        txt(sl,qos,9.65,yy+.24,2.5,.50,14,True,ink)
    takeaway(sl,'10 Mbps 瓶颈 + 随机丢包：大帧视频与紧急小包，在同一出口发生冲突。')
    # 04 — transport choices, carefully scoped.
    sl=page(prs,'蓝牙、TCP 和 UDP，为什么都要做取舍？','本课题的视频需要约 8.28 Mbps；不同传输方式解决的是不同问题。')
    table(sl,['方式','适合什么','在本课题中的约束'],[
        ['BLE 1M / 2M PHY','低功耗传感与短报文','物理速率 1 / 2 Mbps，低于视频需求'],
        ['传统 TCP 字节流','完整、可靠、按序交付','缺口等待重传，会延迟后续画面交付'],
        ['直接使用 UDP','无需等待重传，应用可控','仍有大帧微突发与缺片毁帧问题']],
        .90,2.10,11.5,2.63,[2.30,3.55,5.65],size=16)
    card(sl,'选择 UDP，再补上实时业务需要的三块能力','应用层分片  /  排队隔离  /  预算内自适应纠错',.90,5.05,11.5,1.17,'mint','teal',17)
    takeaway(sl,'可靠性与实时性要按业务分工：视频优先保新鲜，问答事务保完整。')
    # 05 — burst convoy.
    sl=page(prs,'平均带宽还没满，控制小包为什么堵了 40 毫秒？','一帧视频扎堆进入 FIFO，后到的小包只能等整支“车队”通过。')
    txt(sl,'单帧视频：37 个分片同时入队',1.00,2.10,8.8,.32,17,True,'coral')
    packet_row(sl,1.00,2.85,w=9.2,h=.52)
    box(sl,10.47,2.85,.63,.52,'teal',None,False,role='diagram')
    txt(sl,'64 B 控制包\n排在队尾',10.15,3.64,2.0,.68,14,True,'teal',PP_ALIGN.CENTER)
    rule(sl,10.78,3.45,10.78,3.62,'teal',1.5,True)
    txt(sl,'瓶颈出口',.98,3.62,2,.30,13,ink='muted')
    rule(sl,8.75,3.79,2.60,3.79,'coral',2,True)
    for x,label,val,detail in [(.85,'单帧线上体积','51,776 B','37 片集中到达'),(4.82,'10 Mbps 排空时间','41.42 ms','整帧等待尺度'),(8.79,'平均利用率','90.2%','平均没满，瞬间已经堵住')]:
        metric(sl,label,val,detail,x,4.48,3.66,1.70,'coral')
    takeaway(sl,'平均利用率解释不了微突发：控制尾时延取决于到达瞬间的积压。')
    # 06 — missing shard.
    sl=page(prs,'画面切成 37 片，少一片就可能毁掉整帧','接收端要求分片齐备；单片擦除会被放大为整帧交付失败。')
    packet_row(sl,.98,2.43,w=9.2,h=.57,missing=14,ink='teal')
    txt(sl,'第 15 片丢失',3.28,3.32,2.4,.36,17,True,'coral',PP_ALIGN.CENTER)
    rule(sl,4.56,3.25,4.56,3.05,'coral',1.4,True)
    card(sl,'整帧重组失败','其余 36 片也无法交付为画面',10.48,2.08,1.95,1.88,'pink','coral',13)
    formula(sl,'frag_intro',r'P_{\mathrm{FLR}}=1-(1-p)^{37}',1.00,4.33,5.1,.50)
    txt(sl,'1 − 0.98³⁷ = 52.65%',6.60,4.27,5.3,.62,30,True,'coral')
    takeaway(sl,'目标：在给定压力条件下，控制 P99 低于 2 ms；2% 丢包时有效帧率超过 19 fps。')
    # 07 — production protocol audit.
    sl=page(prs,'分片控制权交给应用，才能看清每个缺口','50 KB 大数据报遇到标准 IPv4 MTU 时，应用报文数和线上分片数并不相同。')
    txt(sl,'20 B 应用头 · 大端序 !2sIHHHQ',.98,1.93,10.8,.31,15,True,'teal')
    packet_header(sl,[('magic 2B',2),('frame_id 4B',4),('total 2B',2),('seq 2B',2),('len 2B',2),('ts_ms 8B',8)],.98,2.65,11.4,.63)
    card(sl,'内核 IPv4 分片：34 片','默认 max_datagram = 60000\n应用层只见 1 个大数据报\n底层缺片，完整 UDP 报文无法交付',.98,3.77,5.48,2.12,'pink','coral',15)
    card(sl,'应用层显式分片：37 片','max_datagram = 1400；源载荷 1380 B\n36 × 1428 B + 1 × 368 B\n线上总量 51,776 B / 帧',6.72,3.77,5.66,2.12,'mint','teal',15)
    takeaway(sl,'MTU = 1500 B、IPv4 无选项且允许分片；应用层显式编号，为定位与纠错提供边界。')
    # 08 — round1 fig1.
    sl=page(prs,'2% 单包丢失，让有效帧率从 20 跌到 9.1 fps','三种分片情景共 27,000 帧；每个情景在 9 个丢包梯度各验证 1,000 帧。')
    rows=[]
    for p in [0,.01,.02,.05,.10]:
        r=point(R1,scenario='mtu_safe_app',p=p)
        rows.append([f'{p:.0%}',f'{float(r["theory_flr"]):.2%}',f'{float(r["measured_flr"]):.2%}',f'{float(r["effective_fps_20"]):.2f}'])
    table(sl,['丢包 p','理论坏帧','实测坏帧','FPS'],rows,.90,2.16,4.05,3.45,[.70,1.11,1.14,1.10],red=[2],size=12.5)
    figure(sl,'fig1_baseline_fragility.png',5.25,2.10,7.15,3.62)
    txt(sl,'指数效应，而非线性损失',5.52,5.95,6.70,.38,21,True,'coral')
    takeaway(sl,'这里的“坏帧”指当前重组器不能完整交付；有效 FPS = 20 × 完整解码比例。')
    # 09 — round1 fig2.
    sl=page(prs,'每 50 毫秒一阵脉冲，控制 P99 等待 40.95 ms','10 Mbps 共享瓶颈，20 fps 视频 + 1 kHz 控制压力；5 ms 传播另计。')
    formula(sl,'fifo_mean',r'E[W]=\frac{T_b^2}{2T}=17.16\ \mathrm{ms}',.92,2.07,4.0,.54)
    txt(sl,'单帧排空：51,776 × 8 ÷ 10⁷\n= 41.42 ms',1.10,2.88,3.70,.67,17,True,'coral')
    table(sl,['指标','含控制负载的 DES'],[['峰值积压','51.840 kB'],['平均等待','18.502 ms'],['P99 等待','40.949 ms'],['最大等待','41.378 ms']],
          .92,3.92,4.0,2.24,[1.64,2.36],red=[2],size=13)
    figure(sl,'fig2_baseline_microburst_queue.png',5.24,2.10,7.15,3.62)
    txt(sl,'小包很小，等待却由整帧决定',5.48,5.97,6.60,.38,20,True,'coral')
    takeaway(sl,'17.16 ms 是忽略控制自负载的理论均值；加入 0.736 Mbps 控制流后，均值为 18.50 ms。')
    # 10 — orthogonal controls.
    sl=page(prs,'三把“手术刀”，分别控制入队、服务和字节预算','不把所有问题塞给一个算法：让每个机制只负责一类失效来源。')
    for x,num,head,body,goal in [(.85,'01','发送端 Pacer','37 个分片拉开间隔\n把集中到达改为步进到达','何时入队'),(4.82,'02','瓶颈出口 Priority','控制走高优队列\n视频走低优队列','谁先服务'),(8.79,'03','预算内 XOR + JPEG','缩减源字节腾出包槽\n加入可恢复的组内校验','发多少字节')]:
        box(sl,x,2.18,3.66,3.45)
        circle(sl,x+.25,2.43,.49,'mint')
        txt(sl,num,x+.25,2.52,.49,.24,13,True,'teal',PP_ALIGN.CENTER)
        txt(sl,head,x+.25,3.12,3.16,.45,21,True,'teal')
        txt(sl,body,x+.25,3.97,3.12,.92,17,ink='muted')
        txt(sl,goal,x+.25,5.04,3.10,.32,16,True,'teal')
    rule(sl,4.55,3.81,4.76,3.81,'teal',2,True);rule(sl,8.52,3.81,8.73,3.81,'teal',2,True)
    takeaway(sl,'时间维度：Pacing + Priority；交付维度：XOR-FEC + 源码率联合分配。')
    # 11 — priority, microscopic timeline.
    sl=page(prs,'非抢占优先级：紧急小包只等当前这一片','正在发送的视频片不打断，发完后先从高优队列取控制包。')
    for x,w,head,fill,ink in [(1.02,3.5,'正在发送：视频片 k','pink','coral'),(4.80,2.2,'控制包先走','mint','teal'),(7.28,4.95,'后续视频片 k+1 … 37','white','muted')]:
        box(sl,x,2.35,w,.95,fill)
        txt(sl,head,x+.15,2.66,w-.30,.33,17,True,ink,PP_ALIGN.CENTER)
    rule(sl,1.02,3.70,12.22,3.70,'muted',1.7,True)
    txt(sl,'小包到达',2.18,3.94,2.0,.30,14,True,'teal')
    rule(sl,2.99,3.85,2.99,3.37,'teal',1.6,True)
    txt(sl,'当前片发完才切换',4.40,3.94,3.2,.31,14,ink='muted')
    formula(sl,'priority',r'S_{\max}=\frac{1428\times8}{10^7}=1.1424\ \mathrm{ms}',1.00,4.77,6.5,.56)
    metric(sl,'控制包 P99 排队时延','1.126 ms','40.949 ms → 1.126 ms · 降低 97.25%',8.05,4.48,4.19,1.76)
    takeaway(sl,'没有高优积压时，只需等当前片的剩余服务时间；一般还要加上前方高优包的服务时间。')
    # 12 — work conservation.
    sl=page(prs,'优先级改变谁先走，改变不了总积压','相同到达、相同链路、持续工作：调整服务顺序不会减少未完成字节数。')
    for x,head,p99,fill,ink in [(.95,'S1  突发 + FIFO','40.949 ms','pink','coral'),(6.83,'S3  突发 + Priority','1.126 ms','mint','teal')]:
        box(sl,x,2.15,5.50,3.62,fill)
        txt(sl,head,x+.25,2.45,5.0,.38,21,True,ink)
        txt(sl,'51.840 kB',x+.25,3.24,5.0,.80,39,True,'ink')
        txt(sl,'完全相同的峰值积压',x+.25,4.11,5.0,.34,16,ink='muted')
        txt(sl,'控制 P99：'+p99,x+.25,4.92,5.0,.41,21,True,ink)
    takeaway(sl,'浅缓冲仍面临突发溢出风险；下一步要从发送端减少扎堆到达。')
    # 13 — pacing timeline and Lindley recurrence.
    sl=page(prs,'帧内步进：把扎堆的分片，均匀摊开发送','相邻分片留出排空时间；混入控制流后，还要给高优业务预留服务能力。')
    txt(sl,'突发发送',.98,2.09,1.8,.33,17,True,'coral')
    rule(sl,2.95,2.85,12.17,2.85,'line',1.4,True)
    for j in range(37):box(sl,3.10+j*.024,2.10,.018,.56,'coral',None,False,role='diagram')
    txt(sl,'37 片挤在 0 ms',4.33,2.22,4.9,.30,15,ink='coral')
    txt(sl,'步进发送',.98,3.56,1.8,.33,17,True,'teal')
    rule(sl,2.95,4.22,12.17,4.22,'line',1.4,True)
    for j in range(37):
        xx=3.10+j*(.92*50/37)*.16
        box(sl,xx,3.48,.12 if j<36 else .031,.56,'teal',None,False,role='diagram')
    txt(sl,'α = 0.92 / 37 片',9.94,3.10,2.20,.25,12,ink='muted',align=PP_ALIGN.RIGHT)
    for xx,label in [(3.1,'0 ms'),(7.1,'25 ms'),(11.1,'50 ms')]:
        rule(sl,xx,4.16,xx,4.28,'line',1)
        txt(sl,label,xx-.35,4.40,1.0,.24,12,ink='muted',align=PP_ALIGN.CENTER)
    formula(sl,'lindley',r'Q_i=L_i+\max(0,\ Q_{i-1}-C_B\Delta\tau)',.98,5.20,7.10,.55)
    txt(sl,'Δτ = αT / N\n纯视频 0.8454 → 混合流约 0.9125',8.25,5.15,4.00,.77,16,True,'teal')
    takeaway(sl,'第 37 片线上只有 368 B，纯视频峰值在第 36 片；混合流临界值是平均速率近似。')
    # 14 — selected scan / ablation.
    sl=page(prs,'跨过混合流边界，峰值积压降到 1.52 kB','相同 1 kHz 控制压力下，逐步增加发包间隔，并与优先级做正交消融。')
    keys=['S1_burst_fifo','S3_burst_priority','S2_pacing_0.85_fifo','S4_pacing_0.85_priority','extra_pacing_0.92_priority']
    names=['S1  突发 + FIFO','S3  突发 + 优先级','S2  步进 0.85 + FIFO','S4  步进 0.85 + 优先级','扩展  步进 0.92 + 优先级']
    rows=[[name,f'{float(R2[k]["peak_buffer_kB"]):.3f}',f'{float(R2[k]["p99_ms"]):.3f}'] for k,name in zip(keys,names)]
    table(sl,['调度方案','峰值 kB','P99 ms'],rows,.90,2.13,7.15,3.91,[4.15,1.50,1.50],green=[4],red=[0],size=13.5)
    for yy,lab,val,detail in [(2.05,'优先级：控制 P99','1.126 ms','降低 97.25%'),(3.48,'步进 α = 0.85：峰值','4.927 kB','降低 90.50%'),(4.91,'步进 α = 0.92：峰值','1.520 kB','降低 97.07%')]:
        box(sl,8.43,yy,3.93,1.21,'mint',None)
        txt(sl,lab,8.64,yy+.13,3.5,.26,13,True,'teal')
        txt(sl,val,8.64,yy+.49,2.42,.50,26,True,'teal')
        txt(sl,detail,11.05,yy+.56,1.10,.47,11.5,ink='muted')
    takeaway(sl,'α = 0.92 时最慢整帧约 45.1 ms 完成，仍在 50 ms 帧周期以内。')
    # 15 — full figure3.
    sl=page(prs,'26,000 个控制包验证：削峰与降时延各司其职','13 组配置 × 2,000 包；同一组到达时刻，分开比较队列积压和尾时延。')
    figure(sl,'fig3_round2_pacing_priority.png',.86,1.94,11.61,4.48)
    for x,head,detail in [(.98,'左图：看尖峰','Pacing 把集中积压摊开'),(4.95,'中图：看尾部','Priority 把 P99 压到约 1.1 ms'),(8.92,'右图：看阈值','控制流使临界步进因子右移')]:
        txt(sl,head,x,6.68,3.42,.31,16,True,'teal')
        txt(sl,detail,x,7.06,3.50,.23,12,ink='muted')
    # 16 — XOR mechanism, no external matrix library.
    sl=page(prs,'每组多发 1 个异或校验包，就能补回单片擦除','校验片是同组源片的按位 XOR；组内任意丢 1 包，源数据仍可精确恢复。')
    txt(sl,'4 个源片生成 1 个校验片',.98,2.01,5.5,.33,17,True,'teal')
    for j in range(4):
        xx=.98+j*1.34;box(sl,xx,2.75,1.02,.70,'mint','teal')
        txt(sl,f'D{j+1}',xx,2.93,1.02,.38,19,True,'teal',PP_ALIGN.CENTER)
        if j<3:txt(sl,'⊕',xx+1.04,2.93,.28,.38,18,ink='muted',align=PP_ALIGN.CENTER)
    for xx in [1.49,2.83,4.17,5.51]:
        rule(sl,xx,3.55,xx,3.93,'teal',1.2)
        rule(sl,xx,3.93,3.50,3.93,'teal',1.2)
    rule(sl,3.50,3.93,3.50,4.14,'teal',1.4,True)
    box(sl,2.87,4.18,1.26,.68,'teal',None)
    txt(sl,'Parity P',2.87,4.39,1.26,.31,16,True,'white',PP_ALIGN.CENTER)
    box(sl,.98,5.35,5.4,.71,'pink',None)
    txt(sl,'D3 丢失：P ⊕ D1 ⊕ D2 ⊕ D4 = D3',1.16,5.57,5.06,.30,17,True,'coral',PP_ALIGN.CENTER)
    txt(sl,'20 B XF 校验头 · !2sIHHHHIH',6.85,2.01,5.5,.34,16,True,'teal')
    packet_header(sl,[('XF',2),('fid',4),('N',2),('start',2),('g',2),('L',2),('frame B',4),('G',2)],6.85,2.91,5.50,.66,True)
    card(sl,'短尾片也能精确恢复','末片线上 368 B，其中源数据 320 B。\n编码右补零到 1380 B；恢复后按\nframe_B 截回原长，字节不多也不少。',6.85,4.07,5.50,2.12,'white','ink',15)
    takeaway(sl,'纯 Python 字节级编解码；531 项边界自检通过，涵盖单擦除、双擦除与短尾恢复。')
    # 17 — 3A main sample and compact three-p grid.
    sl=page(prs,'加入分组异或后，2% 丢包的坏帧率降到 3.9%','36,000 帧字节级恢复验证；36 个点中，35 个理论值落在逐点 95% Wilson 区间内。')
    formula(sl,'xor_success',r'P_{\mathrm{FLR}}=1-\prod_m(1-p)^{g_m}(1+g_mp)',.92,2.08,5.05,.56)
    metric(sl,'p = 2%：No FEC → G = 4','51.9% → 3.9%','坏帧率下降；恢复成功的帧均经 OpenCV 解码',.98,3.07,5.0,1.72,'teal')
    txt(sl,'9.62 → 19.22 fps',1.13,5.34,4.75,.55,28,True,'teal')
    rows=[]
    for g,k in [(0,0),(8,5),(6,7),(4,10)]:
        vals=[]
        for p in [.01,.02,.05]:
            rr=point(R3A,G=g,p=p)
            vals.append(f'{float(rr["measured_flr"]):.1%}\n{float(rr["effective_fps"]):.2f} fps')
        rows.append([('No FEC' if not g else f'G={g} / K={k}')]+vals)
    txt(sl,'每格：实测坏帧率 / 有效 FPS',6.43,2.13,5.7,.30,13,ink='muted')
    table(sl,['N = 37','p = 1%','p = 2%','p = 5%'],rows,6.36,2.76,6.0,3.46,[1.68,1.44,1.44,1.44],green=[3],red=[0],size=13)
    takeaway(sl,'最后一组按实际源片数建模：例如 N = 37、G = 4，末组只有 1 个源片。')
    # 18 — deliberate reversal: adding redundancy is not free.
    sl=page(prs,'盲目加纠错，为什么反而只剩 0.7 fps？','47 包挤进 37 包预算：抵御无线丢包的冗余，先制造了自己的拥塞。')
    card(sl,'静态 FEC 的带宽账本','37 源片 + 10 校验片 = 47 包 / 帧\n\n视频 10.57 + 控制 0.74\n= 11.31 Mbps > 10 Mbps',.98,2.09,6.0,3.82,'pink','coral',21)
    metric(sl,'超过安全包槽预算','27.03%','预算稀释模型额外擦除率约 21.28%',7.30,2.09,5.05,1.77,'coral')
    metric(sl,'2% 无线丢包：Baseline → 静态 FEC','9.38 → 0.70 fps','无拥塞惩罚时，静态 FEC 理论为 19.31 fps',7.30,4.12,5.05,1.77,'coral')
    takeaway(sl,'自拥塞数值来自独立预算稀释模型：pc = max(0, 1 − 37 / 47)，不是有限队列实测丢包。','pink','coral')
    # 19 — source-channel allocation.
    sl=page(prs,'腾笼换鸟：少发源字节，才有空间装纠错包','同一张纹理基准图：Q55 → Q30，字节数少 44.2%，相对 PSNR 下降约 0.21 dB。')
    rows=[]
    for q in [55,40,30]:
        r=point(CAL,quality=q)
        rows.append([f'Q{q}',f'{int(r["jpeg_bytes"]):,}',r['N'],f'{float(r["psnr_db"]):.2f}'])
    table(sl,['JPEG Q','字节数','源片 N','PSNR dB'],rows,.94,2.20,5.37,2.61,[1.18,1.67,1.10,1.42],green=[2],size=14)
    txt(sl,'37 源片 → 21 源片 + 6 校验片',1.06,5.24,5.21,.65,22,True,'teal')
    card(sl,'联合选择，不是固定降画质','根据丢包估计，选择 Q 与纠错组长 G，\n兼顾画面质量和完整交付概率。\n\n预算只设上限，不要求全部填满。',6.64,2.09,5.70,2.78,'mint','teal',17)
    formula(sl,'budget',r'N(Q)+K\leq37,\quad K\in\{0,\lceil N(Q)/G\rceil\}',6.63,5.19,5.72,.52)
    takeaway(sl,'收益定义：PSNR(dB) × 完整交付比例；低丢包优先画质，较高丢包时让出空间给冗余。')
    # 20 — round3 overview: the 75k figure is the WHOLE round.
    sl=page(prs,'整轮 75,000 帧验证：2% 丢包下恢复到 19.70 fps','其中纠错 36,000 帧、预算内三策略 39,000 帧；5% 丢包时仍达 18.08 fps。')
    figure(sl,'fig4_round3_fec_adaptation.png',.86,1.92,11.61,3.42)
    rows=[]
    for p in [0,.01,.02,.05]:
        rr=point(R3B,strategy='joint_adaptation',wireless_p=p)
        base=point(R3B,strategy='baseline',wireless_p=p)
        naive=point(R3B,strategy='naive_static_fec',wireless_p=p)
        config=f'Q{rr["quality"]} / '+('无 FEC' if int(rr['G'])==0 else f'G{rr["G"]}')
        rows.append([f'{p:.0%}',config,f'{int(rr["N"])+int(rr["K"])}',f'{float(base["effective_fps"]):.2f}',f'{float(naive["effective_fps"]):.2f}',f'{float(rr["effective_fps"]):.2f}'])
    table(sl,['无线丢包','自适应档位','总包数','无纠错 FPS','静态 FEC FPS','联合 FPS'],rows,
          .94,5.62,11.43,1.55,[1.12,2.45,1.35,2.10,2.31,2.10],green=[2,3],size=12.5)
    # 21 — relay scaling is an architecture model.
    sl=page(prs,'公网房间中继：保活有条件，扩展要算出口带宽','客户端每 8 秒发心跳；单台 1 Gbps 出口的理想复制上限约 120 路。')
    card(sl,'8 秒心跳：同时受两种超时约束','出站注册建立可回包路径。\n心跳需要同时早于 NAT 映射超时，\n以及中继端 30 秒客户端过期时间。',.98,2.10,5.47,2.40,'white','teal',17)
    formula(sl,'heartbeat',r'(m+1)T_{\mathrm{hb}}+J<\min(T_{\mathrm{NAT}},30\,\mathrm{s})',.98,5.05,5.47,.50)
    # A native 2-level forwarding tree, an architectural option rather than a deployment.
    nodes=[(9.26,2.16),(7.56,3.49),(10.96,3.49),(7.00,4.83),(8.12,4.83),(10.40,4.83),(11.52,4.83)]
    for i,(xx,yy) in enumerate(nodes):
        circle(sl,xx,yy,.51,'teal' if i<3 else 'mint','teal')
    for a,b in [(0,1),(0,2),(1,3),(1,4),(2,5),(2,6)]:
        rule(sl,nodes[a][0]+.255,nodes[a][1]+.51,nodes[b][0]+.255,nodes[b][1],'teal',1.4,True)
    txt(sl,'星型复制 → 多级转发树',7.0,5.73,5.12,.35,19,True,'teal',PP_ALIGN.CENTER)
    takeaway(sl,'出口 B = M × 8.284 Mbps；K 叉树叶节点 M = Kᴴ。每个中继仍要满足自身出口预算。')
    # 22 — one consolidated honest evidence boundary.
    sl=page(prs,'下一步：把算法放进有限队列与真实弱网检验','当前平台：Windows / Python，确定性排队仿真 + 真实 JPEG 与 XOR 编解码验证。')
    for x,head,body in [(.90,'无限缓冲 DES','测排队与未完成工作量\n有限队列丢包留待实网'),(4.87,'独立擦除 + 预算稀释','无线丢包与预算擦除独立\n尚未覆盖突发相关丢包'),(8.84,'理想估计与单图标定','使用已知丢包率 p̂ = p\nPSNR 源于一张纹理图')]:
        card(sl,head,body,x,2.05,3.59,1.96,'white','ink',14.5)
    steps=[('01','协议合入','VR / XF 协商\n过期帧及时丢弃'),('02','真实调度','Pacer 接入发送端\n中继设有界双队列'),('03','有限队列','Linux netns + tc\n10mbit / limit 30'),('04','在线反馈','滑动窗口 + EWMA\n闭环选择 Q 与 G')]
    for i,(num,head,body) in enumerate(steps):
        xx=.90+i*2.98;box(sl,xx,4.49,2.67,1.67,'mint',None)
        txt(sl,num,xx+.18,4.66,.42,.30,17,True,'teal')
        txt(sl,head,xx+.72,4.66,1.77,.31,17,True,'teal')
        txt(sl,body,xx+.18,5.22,2.31,.68,14,ink='muted')
        if i<3:rule(sl,xx+2.74,5.30,xx+2.90,5.30,'teal',1.7,True)
    takeaway(sl,'软件原型与实验扩展分开核验：尚需实机集成、Tail-Drop、相关丢包及端到端时延验证。')
    # 23 — complete results.
    sl=page(prs,'三项机制分工，让弱网图传与告警都更可用','102,000 帧视频 + 26,000 个控制包构成证据链；结果对应本报告给定压力条件。')
    for x,lab,value,detail in [(.90,'控制流 P99 排队','40.95 → 1.13 ms','下降 97.25%'),(4.87,'瓶颈峰值积压','51.84 → 1.52 kB','下降 97.07%'),(8.84,'2% 丢包有效帧率','9.38 → 19.70 fps','提升约 110%')]:
        metric(sl,lab,value,detail,x,2.04,3.59,1.72)
    table(sl,['问题','机制','数学边界 / 账本','实验结论'],[
        ['缺口难定位','MTU-safe 应用分片','1380 B 载荷 · N = 37','分片可编号、可定位'],
        ['告警排在整帧后','非抢占优先级','单满片服务时间 1.1424 ms','控制等待压到单片尺度'],
        ['帧级微突发','帧内步进 Pacing','混合流临界 α ≈ 0.9125','峰值降至约 1.52 kB'],
        ['缺片毁帧 / 冗余超预算','XOR + JPEG 联合分配','N + K ≤ 37','2% 丢包下 19.70 fps']],
          .94,4.23,11.43,2.24,[2.08,2.40,3.55,3.40],green=[3],size=12.5)
    takeaway(sl,'先分清问题，再为机制分工：到达节奏、服务次序、源与冗余的预算，共同决定可用性。')
    # 24 — reproducibility and questions, still light-background.
    sl=page(prs,'感谢各位老师聆听 · 请批评指正','实验可复现：seed = 20261111；脚本、统计表与原始逐包 / 逐帧记录随项目保存。')
    info=[('协议分片与基线','round1_baseline_eval.py','27,000 帧 · 9 个丢包梯度'),('步进与优先级调度','round2_pacing_priority_eval.py','13 组配置 · 26,000 个控制包'),('异或与联合码率分配','round3_fec_adaptation_eval.py','75,000 帧 · 531 项编解码自检'),('房间中继与扩展账本','relay_server.py','8 秒心跳 · 30 秒客户端 TTL')]
    for i,(head,path,detail) in enumerate(info):
        xx=.98+(i%2)*5.85;yy=2.09+(i//2)*1.88
        box(sl,xx,yy,5.5,1.55)
        txt(sl,head,xx+.23,yy+.19,5.04,.35,19,True,'teal')
        txt(sl,path,xx+.23,yy+.73,5.04,.30,14,ink='ink',font='Consolas')
        txt(sl,detail,xx+.23,yy+1.15,5.04,.25,12.5,ink='muted')
    txt(sl,'Questions & Discussion',.98,6.48,11.35,.56,29,True,'teal',PP_ALIGN.CENTER)
    assert len(prs.slides)==24
    return prs


# Spoken text is deliberately written for the ear. Tables hold the precision;
# the narration explains causality without reading every decimal aloud.
SPEECH = [
'''各位老师好。我们研究的是户外弱网下，智能眼镜怎样同时传好现场画面和紧急告警。听起来是两种数据一起发送，实际却有两个很尖锐的问题：大画面会堵住小告警，画面拆成分片以后，又可能缺一片就整帧失败。接下来，我们从一个现场场景出发，说明这两个问题怎样出现，再用排队建模和纠错实验解释，我们为什么这样设计。''',
'''想象一名救援人员正在山地搜救，或者一名巡检人员正在高处操作设备。他的双手都被工具占着，但远端专家需要知道他看到了什么，身体状态是否正常。智能眼镜的价值，就是把现场视角和状态一起带回指挥中心，而不要求操作人员停下来拿手机。

请看这条路径：现场采集，经过户外无线网络，再由公网房间中继转到远端。复杂推理可以交给边云，眼镜端尽量保持轻量。这样一来，网络就成了现场与远端之间的关键连接。画面连续到达很重要，危险出现时，告警及时到达同样重要。''',
'''沿着刚才这条链路，实际会同时出现三类业务。视频像持续行驶的大车队，数据多，还不断产生新画面。心率和控制像紧急车辆，包很小，但我们希望它尽快通过。云端问答则像一笔事务，重点是把请求和回答完整交付。

这三种业务的要求并不相同。如果把它们简单地丢进同一个出口，网络只会按到达顺序处理，并不会自动理解哪一个更紧急。尤其当上行只剩下 10 Mbps，视频已经占去大部分容量时，业务之间的冲突就会变得非常明显。''',
'''那为什么不直接换一个通用协议？先看蓝牙。本课题考虑的 BLE 低功耗链路，适合传心率这样的短报文，但常用物理速率低于这路视频的需求。再看 TCP，它擅长可靠、按序地交付数据；不过，当字节流中间缺了一段，后面的内容可能要等这个缺口补齐，实时画面的新鲜度就会受到影响。

UDP 给了我们更大的应用控制空间，但也不会自动解决实时性。它既不替我们安排紧急业务，也不替我们恢复缺失的图像片。所以我们的选择是，在 UDP 上补齐分片、排队隔离和预算内纠错这几项能力。''',
'''先看第一个问题。屏幕上这一长串橙红色小块，代表同一帧画面的 37 个分片。它们几乎同时进入出口队列，后面才到的绿色控制包，即使只有几十字节，也得排在整支车队之后。

下面这笔账很直观：一帧包含各层头部以后，大约需要 41 毫秒才能通过这条瓶颈。于是，控制包自己虽然很快就能发完，却可能先等上几十毫秒。这里最值得注意的是，平均负载只有九成左右。平均带宽没有用满，不代表每个瞬间都不拥堵；真正堵住小包的，是集中到达的这一整帧。''',
'''第二个问题发生在接收端。我们把画面拆成小包，是为了方便传输，但接收端仍然要把所有源片收齐，才能把它交给解码器。图中只缺了一个位置，其余分片就无法拼成完整画面。

公式其实只是在算一件事：37 片必须同时成功到达。单片看起来只有 2% 的丢失概率，累积到整帧，理论坏帧率却超过一半。所以我们要同时处理两个方向：让小包及时通过，也让视频在缺片以后仍然有机会恢复；并且，所有补救都不能无限增加带宽。''',
'''要补救，首先得知道缺口在哪里。顶部这张包头图里，最重要的是帧号、总片数和片序号：它们让接收端能判断，这一片属于哪张画面，整帧还缺哪个位置。

如果直接把一张大 JPEG 装进一个 UDP 数据报，在标准 MTU、允许 IPv4 分片的条件下，内核还会继续把它拆开。这些底层片缺失时，应用拿不到完整报文，也无法独立处理其中的缺口。因此，我们显式采用应用层小分片。请看右侧，每片都带可识别的编号，原来的大报文变成 37 个源片；这才给后面的纠错设计提供了抓手。''',
'''接下来用数据确认，刚才的放大效应是不是只存在于公式里。我们使用真实可解码的 JPEG，按生产协议格式分片，再对每个传输单元施加独立随机丢失。不同情景、不同丢包梯度，都使用固定的帧数验证。

请重点看左表高亮的这一行：单包丢失率是 2%，实际坏帧率达到 54.5%，有效帧率只剩 9.1 fps。右侧曲线也说明，分片越多，整帧越脆弱。理论和样本会有统计波动，但趋势一致：对需要完整重组的画面，少量包丢失会变成显著的帧损失。''',
'''再看排队实验。为了把共享出口的冲突放大出来，我们让视频按固定周期突发到达，同时加入高频控制压力。右图左边的锯齿，表示每到一帧，未完成工作量就突然涨上去，然后链路慢慢把它排空。

右图的分布告诉我们，问题不只发生在个别极端样本上。控制包的平均等待已经超过十几毫秒，P99 接近 41 毫秒。这些都是排队时间，传播时延还要另外计算。也就是说，这部分延迟主要由我们自己的入队节奏造成，因此可以通过改变发送和调度方式来改善。''',
'''现在把整体方案放在一张图里。第一把手术刀放在发送端，控制分片何时入队：把扎堆到达改成有间隔地到达，这就是步进整形。第二把放在瓶颈出口，控制谁先获得服务：紧急小包进入高优队列。

第三把放在编解码端，控制到底发多少源字节、多少校验字节。它不是一味增加冗余，而是在固定预算里重新分配。下面我们先解决时间上的冲突，再回到缺片恢复。这样能分别看清，每项改善究竟由哪个机制带来。''',
'''优先级的思路，可以理解为给紧急车辆让路。正在通过出口的视频片不被打断，但它一发完，出口就先检查高优队列。控制包不用再等后面那几十个视频片，只需要等当前这一片结束。

下方算例把等待尺度说清楚了：一个满长视频片通过这条链路，约需 1.14 毫秒。没有前方高优积压时，控制包就被限制在这个剩余服务尺度内。实验里，P99 从大约 41 毫秒降到了约 1.13 毫秒。我们没有把链路变快，而是让紧急业务不再为整帧视频让路。''',
'''到这里，大家可能会问，既然告警已经很快，为什么还要做步进？请比较这两张卡。启用优先级以后，小包等待明显缩短了，但峰值积压完全没变，还是同样多的未完成字节。

原因是优先级只改变服务顺序，并没有让已经进入队列的视频凭空消失。如果实际设备缓冲区比较浅，这一大团突发仍然可能超过容量。所以优先级解决了谁先走，却没有解决为什么大家挤在一起。要降低这种溢出风险，还得往前一步，改变发送端的到达节奏。''',
'''这就是步进整形。请看两条时间轴：上面是所有分片挤在起点，下面是在帧周期里按间隔送出。链路一边接收、一边排空，队列自然不再长时间背着整帧的工作量。

下面的递推式也很朴素：上一片留下的积压，先减去两次到达之间已经发走的字节，再加上这一片。这里有两个工程细节。第一，最后一个包比较短，所以纯视频的峰值不一定在最后一包。第二，控制流也会占出口时间，因此加入控制负载以后，需要留出更大的发送间隔。右侧阈值的移动，表达的正是这个资源竞争关系。''',
'''这页把方案放在同一张表里比较。先看前两行：只有优先级，时延能大幅下降，但积压不变。再看中间两行：步进把积压压下去了，配上优先级以后，小包等待也维持在单片尺度。

最后一行进一步拉开发包间隔，峰值降到约 1.52 kB。同时，最慢整帧仍能在下一帧到来之前发完。这里并不是间隔越大越好，还要照顾帧的完成时间。我们最终是在峰值积压、控制等待和帧周期之间，找到一个满足当前负载的工作点。''',
'''请用三个动作看这张实验图。先看左边，突发模式像一排尖峰，步进以后，峰值明显贴近地面；这说明到达整形确实减少了瞬时积压。再看中间，优先级方案的分布集中到毫秒级，长尾被明显压短。

最后看右边，控制业务加入以后，临界参数向右移动。它提醒我们，整形参数不能只按视频自身计算。这组对比使用相同的到达样本，分别改变整形和服务次序，因此能看清两者的作用分工：一个削峰，一个缩短紧急业务的等待。还有一个值得保留的观察：当步进足够充分，FIFO 本身也会变快。所以我们的结论是机制的直接作用不同，而不是任何负载下都必须同时打开全部机制。''',
'''解决了排队，再看怎样补回丢片。左边的例子里，四个源片一起做按位异或，生成一个校验片。假设第三片丢了，接收端拿校验片，再与其他三个源片异或，就能恢复缺失内容，因为已经出现两次的比特会互相抵消。

这种方法每组只能应对一个擦除，但实现很轻量。如果同组同时缺了两个源片，单个校验关系就不够用了。因此，分组大小决定的不只是额外发多少包，也决定了多次丢失撞进同一组的机会。右侧包头还解决了短尾问题：最后一片不足长度时，编码先补零；恢复完成，再按原帧总长准确裁回去。我们的自检既检查能不能恢复，也检查恢复后的字节是否和原始帧完全相同。''',
'''异或到底能救回多少帧？左侧公式按组计算：只要各组都能完整交付源数据，整帧就能恢复；末组不足长度，也按实际源片数计算。

请看右表中间这一列，同样是 2% 的无线丢失，不加纠错时，一半以上的帧失败；每四个源片加一个校验后，实际坏帧率降到 3.9%，有效帧率回到约 19.2 fps。恢复后的字节还会进入真实解码器检查。这里先证明纠错机制本身有效，但还没有回答一个关键问题：新增的校验包，链路是否装得下？''',
'''答案是，直接加，很可能装不下。这就是整个方案的第二个转折。原来一帧有 37 个源片，再硬加十个校验片，总共变成 47 包。把视频和控制的线上速率一起算进去，需求已经超过瓶颈容量。

在我们的预算稀释模型里，超额发送会引入额外擦除。结果很反直觉：本想抵御无线丢包，实际却制造了更大的自拥塞，有效帧率跌到约 0.7 fps。问题不在于异或没有恢复能力，而在于我们拿超出预算的流量，去换取本来有价值的冗余。''',
'''所以破局不是继续往上堆校验，而是腾笼换鸟。请看左表，调低 JPEG 质量参数，源字节和源片数都会减少；这些省下来的包槽，就可以分配给纠错。对这张纹理基准图，字节数下降比较明显，而相对 PSNR 的变化较小。

右侧规则把这个想法变成自动选择：根据丢包估计，比较不同画质和纠错组长的交付收益，同时严格检查总包数不越线。信道好时保留较高画质，丢包上来以后，适当让出源编码空间。预算是上限，不必为了用满它而发送没有收益的字节。''',
'''最后看联合结果。上面的整轮实验，把纯纠错恢复和预算内三策略比较放在一起。请重点看中间的有效帧率曲线：无纠错方案随着丢包增加快速下跌，静态冗余受超预算影响，而自适应方案能在预算内保持较高的完整交付比例。

下面的轨迹表说明它不是凭空多了带宽，而是切换了工作点。在 2% 丢包时，有效帧率约为 19.7；到了 5%，仍有约 18 帧，明显高于基线。这里的关键收益，是把同一份无线资源，重新分给更有助于交付的源数据和校验数据。''',
'''还有一个工程问题：公网中继能扩到多大？先看左边，客户端周期性发心跳，既要维持可回包的网络映射，也要避免被中继端判定过期。这里不能只盯着一个固定秒数，还要考虑漏发和抖动，以及实际网络的超时条件。

右边是出口带宽账本。一个源流复制给越多接收端，服务器出口消耗就越大。树形级联可以把复制任务分散到多级节点，但不会消灭带宽成本，每个节点仍然要守住自己的出口预算。这是下一步架构扩展的模型依据。''',
'''在给出结论之前，把证据边界集中说明。当前实验运行在 Windows 的 Python 环境，排队部分是离散事件仿真，JPEG 编解码和异或恢复则是真实执行。排队模型使用无限缓冲，丢包采用独立擦除与预算稀释，参数选择使用理想丢包估计。

因此，下一步要沿着下方四步路线，把机制接入实际发送与中继程序，再用 Linux 有限队列观察真实溢出，最后加入在线丢包反馈。同时还要扩展自然场景和相关丢包测试。当前结果回答机制为什么有效，实网集成将进一步回答它在不同设备和网络上能保持多少收益。''',
'''最后把结果收束到最初两个问题。告警被整帧堵住，我们用优先级改变服务次序；视频微突发撑高积压，我们用步进改变到达节奏；缺片毁帧又不能无限加冗余，我们在预算里联合选择画质和纠错。

上面三组指标分别对应这三类改善。整个研究最核心的结论，是先把失效原因分开，再让机制各司其职，最后用同一份带宽账本把它们约束在一起。''',
'''以上是我们的汇报。这里列出了复现实验和中继程序的索引，原始记录与统计结果都随项目保留。感谢各位老师聆听，请批评指正。''',
]

QA = [
('为什么不用 TCP，或者直接用成熟的 RTP / WebRTC？',
 'TCP 的可靠按序交付适合事务；实时画面更关注截止时间与新鲜度，并非所有丢失都值得等待重传。本课题选择 UDP 便于独立验证分片、调度和预算纠错，不声称优于成熟媒体栈。后续应在相同网络条件下加入 RTP / WebRTC 对照。'),
('优先级可以保证所有告警都在 1.14 ms 内发出吗？',
 '单片上界成立的前提是前面没有高优积压，且不打断当前在发的包。一般等待还包括前方高优包的服务时间。本次压力样本的最大等待低于满长视频片服务时间，但不能把它当成任意高优到达模式下的无条件保证。'),
('你们测的是实网，还是仿真？',
 '排队是 Windows / Python 中的非抢占离散事件仿真；JPEG 重编码、生产报文格式分片、XOR 字节恢复与解码校验是真实执行。无线擦除、10 Mbps 瓶颈及预算惩罚是模型，尚未完成眼镜与物理弱网链路的端到端集成测量。'),
('为什么加 FEC 会掉到 0.7 fps？这个数字能代表真实路由器吗？',
 '47 包超出 37 包槽预算，模型按 pc = 1 − 37/47 引入独立擦除，再叠加无线丢包。因而 0.70 fps 是该预算模型中的样本结果，不是实际 Tail-Drop 的普遍预测。没有拥塞惩罚时，同一静态 FEC 在 2% 无线丢包下的理论有效帧率约 19.31 fps。'),
('Q55 降到 Q30 只差 0.21 dB，是否说明真实画质几乎不变？',
 '不能这样推广。这是同一张 512×384 高频纹理基准图的相对 PSNR 标定，图像本身的误差分布影响很大；没有做主观清晰度或目标识别准确率验证。当前目标函数还是 PSNR(dB) 乘交付比例的效用分数，不是标准视频 PSNR。')
]


def clock_format(sec):
    return f'{sec//60:02d}:{sec%60:02d}'


def write_speech(prs):
    assert len(SPEECH)==len(PAGES)==24
    count=sum(len(re.findall(r'[\u4e00-\u9fff]|[A-Za-z]+|\d+(?:\.\d+)?',s)) for s in SPEECH)
    chinese=sum(len(re.findall(r'[\u4e00-\u9fff]',s)) for s in SPEECH)
    lines=['# AIGlass 智能眼镜弱网通信答辩',
           '', '20 分钟自然讲述版 · 24 页', '',
           '对应幻灯片：`AIGlass_智能眼镜弱网通信答辩.pptx`。', '',
           f'口播约 {count:,} 字词（其中中文 {chinese:,} 字），不含导航与答辩备询。导航行不用念；看图时自然停顿，数字只讲量级和关键对比。', '',
           '讲述主线：现场需要 → 小包被堵 / 大帧易丢 → 分片可定位 → 步进与优先级 → 异或恢复 → 冗余超预算反转 → 预算内联合选择 → 实网验证路线。', '', '---', '']
    elapsed=0
    for i,(p,body,dur) in enumerate(zip(PAGES,SPEECH,SECONDS)):
        time=f'{clock_format(elapsed)}–{clock_format(elapsed+dur)}';elapsed+=dur
        note=f'建议用时 {dur} 秒 | 时间节点 {time}\n\n{body}'
        prs.slides[i].notes_slide.notes_text_frame.text=note
        lines += [f'## 第 {i+1:02d} 页｜{p["title"]}', '',
                  f'> 时间节点：**{time}**｜建议用时：{dur} 秒。', '', body, '']
    lines+=['---','','## 答辩备询（不计入 20 分钟）','']
    for i,(q,a) in enumerate(QA,1):lines += [f'### {i}. {q}', '', a, '']
    lines+=['## 数据与措辞速查（不上台朗读）','',
        '- 27,000 帧为基线三情景合计；Round 3 共 75,000 帧，其中实验 3A 为 36,000、3B 为 39,000。整套图像实验合计 102,000 帧。',
        '- p=2% 时，R1、3A、3B 的无纠错 FPS 分别为 9.10、9.62、9.38，来自不同的 1,000 帧样本批次；同一页的策略对比使用对应批次，理论无纠错坏帧率始终为 52.65%。',
        '- 26,000 控制包为 13 组配置各 2,000 包的合计；每组复用同一批到达时刻，不能当成独立的同分布总体。',
        '- GTP 11 B 指完整心率报文，不是包头。1 kHz / 64 B 是控制压力负载，不是人体心率变化频率。',
        '- XF 20 B 头格式为 `!2sIHHHHIH`；末片线上 368 B 中有 320 B 源载荷，其余 48 B 为 IPv4、UDP 与应用头。',
        '- α=0.92 的最大整帧完成时间约 45.12 ms；46.57 ms 对应 α=0.95。0.9125 是计入平均控制负载后的流体边界近似。',
        '- 高优 P99 从 40.95 降到 1.13 ms，约缩短 36 倍；不是两个完整数量级。',
        '- 单机 1 Gbps / 8.284 Mbps 理想上限约 120 路，未扣协议、安全余量和其他处理开销。树形级联为模型，尚未部署。',
        '- 眼镜功耗与本地 YOLO 用时没有本次实机测量，不使用“<2W”或“8ms”作为已证实指标。',
        '- 工程集成仍需补拥塞控制、协议协商、真实 BLE / Wi-Fi 共享链路、编码算力开销、相关丢包与端到端截止时间评估。', '',
        '## 原理参考（讲述依据，不作为实测结果）','',
        '- [Bluetooth SIG：LE 1M / 2M 物理层](https://www.bluetooth.com/wp-content/uploads/Files/Specification/HTML/Core_v6.3/out/en/low-energy-controller/radio-physical-layer-specification.html)。本报告限定常用 BLE 1M/2M，不概括所有蓝牙版本与 PHY。',
        '- [RFC 9293：TCP 的可靠按序字节流与重传](https://www.rfc-editor.org/rfc/rfc9293.html)。不把所有 TCP 丢包等同于固定百毫秒卡顿。',
        '- [RFC 8085：UDP 应用与分片使用建议](https://www.rfc-editor.org/rfc/rfc8085.html)。显式小分片仍需路径 MTU、拥塞控制及安全机制配合。', '']
    MD.write_text('\n'.join(lines),encoding='utf-8')
    return dict(spoken_mixed_tokens=count,spoken_chinese_characters=chinese,total_seconds=elapsed,
                pages=len(PAGES),qa_count=len(QA),per_page_seconds=SECONDS)


def validate(prs, speech):
    bounds=[];overlaps=[]
    for e in ELEMENTS:
        sh=e['shape'];b=(sh.left/914400,sh.top/914400,sh.width/914400,sh.height/914400)
        if b[0]<-.01 or b[1]<-.01 or b[0]+b[2]>W+.01 or b[1]+b[3]>H+.01:
            bounds.append(dict(page=e['page'],name=sh.name,bounds=b))
    # Text, tables, figures and formulas must not overlap each other. Containers,
    # intentional diagram overlays and the cover's background artwork are excluded.
    solid={'text','header','page','table','figure','formula'}
    for i,a in enumerate(ELEMENTS):
        if a['role'] not in solid:continue
        for b in ELEMENTS[i+1:]:
            if a['page']!=b['page'] or b['role'] not in solid:continue
            aa,bb=a['shape'],b['shape']
            ix=min(aa.left+aa.width,bb.left+bb.width)-max(aa.left,bb.left)
            iy=min(aa.top+aa.height,bb.top+bb.height)-max(aa.top,bb.top)
            if ix>Inches(.018) and iy>Inches(.018):
                overlaps.append(dict(page=a['page'],a=aa.name,b=bb.name,width=ix/914400,height=iy/914400))
    table_issues=[]
    for entry in TABLES:
        for row in entry['shape'].table.rows:
            for cell in row.cells:
                pr=cell._tc.get_or_add_tcPr()
                for side in ['L','R','T']:
                    ln=pr.find(qn('a:ln'+side))
                    if ln is None or ln.find(qn('a:noFill')) is None:
                        table_issues.append(dict(page=entry['page'],side=side))
    for f in FORMULAS:assert .40<=f['height_in']<=.60,f
    for f in FIGURES:
        assert abs((f['width_in']/f['height_in'])/(f['pixels'][0]/f['pixels'][1])-1)<1e-6
    text='\n'.join(sh.text for sl in prs.slides for sh in sl.shapes if sh.has_text_frame)
    forbidden=[word for word in ['第一阶段','历史版本','Theorem','Proposition','SECTION 01','Source: experiments'] if word in text]
    result=dict(pages=len(prs.slides),canvas_inches=[W,H],speech=speech,formula_images=FORMULAS,
                experimental_figures=FIGURES,tables=len(TABLES),table_data_rows=[t['data_rows'] for t in TABLES],
                bounds_issues=bounds,unintended_overlap_issues=overlaps,table_border_issues=table_issues,
                forbidden_text=forbidden,no_portrait=True,
                evidence='Frozen Round 1–3 CSV/JSON; no new network measurements claimed')
    (WORK/'validation.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    assert not bounds,bounds
    assert not overlaps,overlaps
    assert not table_issues,table_issues
    assert not forbidden,forbidden
    return result


def main():
    WORK.mkdir(exist_ok=True);ASSETS.mkdir(exist_ok=True)
    production=['protocol.py','relay_server.py','glasses_main.py','display_main.py']
    before={f:hashlib.sha256((ROOT/f).read_bytes()).hexdigest() for f in production}
    prs=build_pages();speech=write_speech(prs)
    validate(prs,speech)
    prs.save(PPT)
    for dest in [Path('D:/Users')/PPT.name,Path('D:/Users')/MD.name]:
        shutil.copy2(PPT if dest.suffix=='.pptx' else MD,dest)
    assert all(hashlib.sha256((ROOT/f).read_bytes()).hexdigest()==digest for f,digest in before.items())
    (WORK/'source_hashes.json').write_text(json.dumps(before,indent=2),encoding='utf-8')
    print(json.dumps(dict(pptx=str(PPT),script=str(MD),**speech),ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()

