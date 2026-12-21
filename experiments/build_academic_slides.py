"""22-page Swiss Academic Grid presentation; all production sources untouched.

python experiments/build_academic_slides.py
Formulae: Matplotlib mathtext, transparent 300-DPI PNG; PPT authoring: python-pptx.
"""
from __future__ import annotations
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import zipfile

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_CONNECTOR
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.xmlchemy import OxmlElement
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT/"experiments"
ASSETS = EXP/"academic_assets"
OUT_NAME = "AIGlass_AR通信架构设计与实验汇报_学术定稿版.pptx"
W, H = 13.333, 7.5
X, RIGHT, WIDTH, GAP = .55, 12.78, 12.23, .25
LEFT_W, RIGHT_X, RIGHT_W = 5.03, 5.83, 6.95
COLORS = {
    "paper":"F8F9FA", "white":"FFFFFF", "soft":"F1F5F9", "border":"CBD5E1",
    "ink":"0F172A", "blue":"1E3A8A", "body":"334155", "muted":"64748B",
    "red":"991B1B", "green":"065F46", "green_bg":"ECFDF5",
    "red_bg":"FEF2F2", "pill":"EFF6FF"}
SERIF = "华文中宋"  # STZHONGS.TTF exists on this Windows host
SANS = "Microsoft YaHei"
RECORDS, IMAGES, FORMULAS = [], [], {}

LATEX = {
    "mtu": r"L_{\mathrm{payload}}\leq \mathrm{MTU}-H_{\mathrm{IPv4}}-H_{\mathrm{UDP}}-H_{\mathrm{app}}"
           "\n" r"=1500-20-8-20=1452\ \mathrm{B}"
           "\n" r"L=1380\ \mathrm{B},\quad N=\lceil 50000/1380\rceil=37",
    "fragility": r"P_{\mathrm{FLR}}(p)=1-(1-p)^N"
                 "\n" r"F_{\mathrm{eff}}=F\cdot(1-\hat{P}_{\mathrm{FLR}})",
    "fifo": r"T_b=\frac{B_{\mathrm{frame}}\cdot 8}{C}=41.42\ \mathrm{ms}"
            "\n" r"E[W_{\mathrm{FIFO}}]=\frac{T_b^2}{2T}=17.16\ \mathrm{ms}",
    "fifo_quantile": r"W_q=\max\left(0,T_b-(1-q)T\right)",
    "priority": r"S_{\max}=\frac{1428\times8}{10^7}=1.1424\ \mathrm{ms}"
                "\n" r"W_{\mathrm{prio}}=R_{\mathrm{active}}+\sum S_{\mathrm{high,ahead}}",
    "priority_mean": r"E[W_{\mathrm{prio}}]=\frac{\sum_i S_i^2}{2T}",
    "pacing": r"\Delta\tau=\frac{\alpha T}{N},\quad C_B=C/8"
              "\n" r"Q_i=L_i+\max\left(0,Q_{i-1}-C_B\Delta\tau\right)"
              "\n" r"\alpha_{\mathrm{crit}}=0.8454\ \longrightarrow\ 0.9125",
    "fec": r"P_{\mathrm{FLR\_XOR}}(N,G,p)=1-\prod_{m=1}^{\lceil N/G\rceil}"
           "\n" r"\left[(1-p)^{g_m}(1+g_mp)\right]",
    "fec_group": r"P_{\mathrm{succ},m}=(1-p)^{g_m+1}+(g_m+1)p(1-p)^{g_m}",
    "joint": r"\max_{Q,G}\ \mathrm{PSNR}(Q)\left[1-P_{\mathrm{FLR\_XOR}}\left(N(Q),G,\hat p\right)\right]"
             "\n" r"\mathrm{s.t.}\quad N(Q)+\lceil N(Q)/G\rceil\leq37",
    "congestion": r"p_c=\max\left(0,1-\frac{37}{N+K}\right)"
                  "\n" r"p_t=1-(1-p_w)(1-p_c)",
    "nat_tree": r"T_{\mathrm{hb}}\leq\frac{T_{\mathrm{NAT\_min}}}{m+1}"
                "\n" r"M_{\mathrm{tree}}(H)=K^H",
    "nat_guard": r"(m+1)T_{\mathrm{hb}}+J<\min(T_{\mathrm{NAT,min}},30\ \mathrm{s})",
    "relay": r"B_{\mathrm{out}}=M R_0,\qquad R_0=8.28416\ \mathrm{Mbps}",
    "xor": r"P=D_1\oplus D_2\oplus D_3\oplus D_4"
           "\n" r"\hat D_3=P\oplus D_1\oplus D_2\oplus D_4",
    "capacity_shift": r"\alpha_{\mathrm{video}}=\frac{N L_{\max}}{C_BT}=0.845376"
                      "\n" r"\alpha_{\mathrm{mixed}}\approx"
                      r"\frac{N L_{\max}}{(C_B-92000)T}=0.912539"}


def render_latex_to_png(latex_str, out_path, fontsize=18, color="#0F172A", dpi=300):
    """Mathtext only; split long equations into aligned, readable math rows."""
    lines = latex_str.split("\n")
    with plt.rc_context({"mathtext.fontset":"stix", "font.family":"STIXGeneral"}):
        fig = plt.figure(figsize=(14, max(.6, .48*len(lines))), dpi=dpi)
        for i, line in enumerate(lines):
            fig.text(0, 1-(i+1)/len(lines), "$"+line+"$", fontsize=fontsize,
                     color=color, ha="left", va="bottom")
        fig.savefig(out_path, dpi=dpi, transparent=True, bbox_inches="tight", pad_inches=.06)
        plt.close(fig)
    im = Image.open(out_path)
    assert im.mode == "RGBA" and im.getextrema()[3][0] == 0
    return Path(out_path)


def color(name):
    return RGBColor.from_string(COLORS.get(name,name))


def flat(shape):
    # Explicit empty local effect list overrides the theme's default shadow.
    shape._element.spPr.append(OxmlElement("a:effectLst"))


def track(slide, shape, role):
    shape.name = f"{role}_{len(slide.shapes):02d}"
    return shape


def rect(slide,x,y,w,h,fill="white",border="border",rounded=False):
    shape=slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE,
                                 Inches(x),Inches(y),Inches(w),Inches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb=color(fill)
    if border:
        shape.line.color.rgb=color(border)
        shape.line.width=Pt(1)
    else:
        shape.line.fill.background()
    flat(shape)
    if rounded:
        shape.adjustments[0]=.5
    return track(slide,shape,"panel")


def line(slide,x1,y1,x2,y2,ink="blue",width=1.2):
    shape=slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1),Inches(y1),Inches(x2),Inches(y2))
    shape.line.color.rgb=color(ink)
    shape.line.width=Pt(width)
    flat(shape)
    return track(slide,shape,"line")


def txt(slide,content,x,y,w,h,size=12.5,ink="body",bold=False,role="body",align=PP_ALIGN.LEFT):
    shape=slide.shapes.add_textbox(Inches(x),Inches(y),Inches(w),Inches(h))
    tf=shape.text_frame
    tf.word_wrap=True
    tf.margin_left=tf.margin_right=0
    tf.margin_top=tf.margin_bottom=0
    for i,row in enumerate(str(content).split("\n")):
        p=tf.paragraphs[0] if i==0 else tf.add_paragraph()
        p.alignment=align
        p.space_after=Pt(3 if role=="body" else 0)
        p.line_spacing=1.25
        # Explicit serif pairing: Chinese STZhongs; Latin Georgia.
        chunks=re.split(r"([\x00-\x7f]+)",row) if role=="title" else [row]
        for chunk in chunks:
            if not chunk:
                continue
            run=p.add_run()
            run.text=chunk
            run.font.name=("Georgia" if chunk.isascii() else SERIF) if role=="title" else SANS
            run.font.size=Pt(size)
            run.font.bold=bold
            run.font.color.rgb=color(ink)
            # CJK font assignment is explicit to avoid theme substitution.
            props=run._r.get_or_add_rPr()
            east=OxmlElement("a:ea")
            east.set("typeface",SERIF if role=="title" else SANS)
            props.append(east)
    return track(slide,shape,role)


def page(prs,section,title,source,badge="THEORETICAL MODEL & DES VERIFICATION"):
    slide=prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb=color("paper")
    index=len(prs.slides)
    txt(slide,section,.55,.35,8.35,.22,10.5,"blue",True,"kicker")
    rect(slide,9.13,.35,3.65,.32,"pill",None,True)
    txt(slide,badge,9.23,.40,3.45,.18,9.5,"blue",True,"badge",PP_ALIGN.CENTER)
    txt(slide,title,.55,.72,12.23,.43,23,"ink",True,"title")
    line(slide,.55,1.20,12.78,1.20)
    txt(slide,source,.55,7.05,10.8,.22,9.5,"muted",role="footer")
    txt(slide,f"Page {index} / 22",11.63,7.05,1.15,.22,9.5,"muted",role="footer",align=PP_ALIGN.RIGHT)
    RECORDS.append({"page":index,"title":title,"source":source,"section":section,"badge":badge})
    return slide


def card(slide,x,y,w,h,title,body,fill="white",ink="body"):
    rect(slide,x,y,w,h,fill)
    txt(slide,title,x+.18,y+.14,w-.36,.28,14.5,"ink",True,"card_title")
    txt(slide,body,x+.18,y+.63,w-.36,h-.78,12.5,ink)


def compact(slide,x,y,w,h,title,body,fill="white",ink="body"):
    rect(slide,x,y,w,h,fill)
    txt(slide,title,x+.12,y+.07,w-.24,.25,14,"ink",True,"card_title")
    txt(slide,body,x+.12,y+.36,w-.24,h-.39,12,ink)


def image(slide,path,x,y,w,h,frame=True,kind="figure"):
    if frame:
        rect(slide,x,y,w,h)
        pad=.12
    else:
        pad=0
    with Image.open(path) as im:
        iw,ih=im.size
    aw,ah=w-2*pad,h-2*pad
    scale=min(aw/iw,ah/ih)
    pw,ph=iw*scale,ih*scale
    shape=slide.shapes.add_picture(str(path),Inches(x+(w-pw)/2),Inches(y+(h-ph)/2),
                                   width=Inches(pw),height=Inches(ph))
    track(slide,shape,kind)
    IMAGES.append({"page":len(RECORDS),"path":str(path),"pixels":[iw,ih],
                   "placed_inches":[pw,ph],"kind":kind,
                   "aspect_error":abs(pw/ph-iw/ih),
                   "actual_emu_aspect_error":abs(shape.width/shape.height-iw/ih)})
    return shape


def formula(slide,key,x,y,w,h):
    rect(slide,x,y,w,h,"soft")
    line(slide,x+.0278,y+.03,x+.0278,y+h-.03,"blue",4)
    return image(slide,FORMULAS[key],x+.17,y+.10,w-.31,h-.20,False,"formula")


def set_border(cell,side,ink=None,width=1):
    tcpr=cell._tc.get_or_add_tcPr()
    tag="a:ln"+side
    node=OxmlElement(tag)
    node.set("w",str(int(width*12700)))
    if ink:
        fill=OxmlElement("a:solidFill")
        c=OxmlElement("a:srgbClr")
        c.set("val",COLORS[ink])
        fill.append(c)
        node.append(fill)
    else:
        node.append(OxmlElement("a:noFill"))
    previous=tcpr.find(qn(tag))
    if previous is not None:
        tcpr.remove(previous)
    earlier={"L":set(),"R":{"lnL"},"T":{"lnL","lnR"},"B":{"lnL","lnR","lnT"}}[side]
    position=sum(child.tag.split("}")[-1] in earlier for child in tcpr)
    tcpr.insert(position,node)


def table(slide,headers,rows,x,y,w,h,widths=None,numeric=None,size=11,row_tints=None):
    shape=slide.shapes.add_table(len(rows)+1,len(headers),Inches(x),Inches(y),Inches(w),Inches(h))
    tb=shape.table
    widths=widths or [1]*len(headers)
    numeric=numeric or set()
    row_tints=row_tints or {}
    for col,weight in zip(tb.columns,widths):
        col.width=Inches(w*weight/sum(widths))
    for ri,row in enumerate([headers]+rows):
        tint=row_tints.get(ri-1)
        bg="blue" if ri==0 else "green_bg" if tint=="good" else "red_bg" if tint=="bad" else "white" if ri%2 else "soft"
        fg="white" if ri==0 else "green" if tint=="good" else "red" if tint=="bad" else "body"
        for ci,value in enumerate(row):
            cell=tb.cell(ri,ci)
            cell.fill.solid()
            cell.fill.fore_color.rgb=color(bg)
            cell.margin_left=cell.margin_right=Inches(.08)
            cell.margin_top=cell.margin_bottom=Inches(.025)
            cell.vertical_anchor=MSO_ANCHOR.MIDDLE
            cell.text=str(value)
            for side in ["L","R","T","B"]:
                set_border(cell,side)
            if ri==0:
                set_border(cell,"T","blue",1.2)
                set_border(cell,"B","blue",1)
            if ri==len(rows):
                set_border(cell,"B","blue",1.2)
            for p in cell.text_frame.paragraphs:
                p.font.name=SANS
                p.font.size=Pt(size)
                p.font.bold=ri==0 or tint=="good"
                p.font.color.rgb=color(fg)
                p.line_spacing=1.25
                p.space_after=Pt(0)
                p.alignment=PP_ALIGN.RIGHT if ci in numeric else PP_ALIGN.LEFT
    return track(slide,shape,"table")


def flow(slide,nodes,x,y,w,h=.88):
    gap=.25
    cw=(w-gap*(len(nodes)-1))/len(nodes)
    for i,(head,body) in enumerate(nodes):
        xx=x+i*(cw+gap)
        rect(slide,xx,y,cw,h,"soft")
        txt(slide,head,xx+.12,y+.1,cw-.24,.25,14,"ink",True,"card_title")
        txt(slide,body,xx+.12,y+.48,cw-.24,h-.52,12,"body")
        if i<len(nodes)-1:
            txt(slide,"→",xx+cw+.03,y+.28,.19,.25,12,"blue",True,"arrow")


def big_figure(slide,name):
    image(slide,EXP/name,.55,1.35,12.23,4.55)


def triples(slide,cards):
    for i,(title,body,fill,ink) in enumerate(cards):
        compact(slide,.55+i*4.16,6.15,3.91,.65,title,body,fill,ink)


def build(prs,r1,r2,r3):
    m=r2["schemes"]
    def p(section,title,source,badge="THEORY & SOFTWARE VERIFICATION"):
        return page(prs,section,title,source,badge)
    # 1
    s=p("AIGLASS // COMPUTER NETWORKS & COMMUNICATIONS",
        "从系统原型到弱网机制：让时延与丢包可解释",
        "Source: production code + experiments/round1_baseline_eval.py / round2 / round3","ACADEMIC PROJECT PRESENTATION")
    rect(s,.55,.08,12.23,.055,"blue",None)
    txt(s,"面向户外高危巡检与应急救援的\n端边云协同AR智能眼镜通信架构设计",.75,1.60,11.7,1.05,23,"ink",True,"title")
    txt(s,"Packet pacing · Non-preemptive priority · Block XOR-FEC · Joint source/channel allocation",
        .77,2.95,11.65,.32,12.5,"muted")
    for i,(head,body,ink) in enumerate([
        ("控制P99：降低97.25%","40.949 ms → 1.126 ms","green"),
        ("峰值积压：降低97.07%","51.840 kB → 1.520 kB","green"),
        ("2%丢包：19.70 fps","预算内联合分配；基线9.38 fps","green")]):
        card(s,.55+4.16*i,3.65,3.91,1.48,head,body,"white",ink)
    flow(s,[("端：视觉与遥测","软件原型已实现"),("边：队列与转发","DES与房间中继"),("云：语义交互","按需问答 / 文本回退")],.55,5.55,12.23,1.10)
    txt(s,"AIGlass课程设计项目组  |  《计算机网络与通信》  |  22页学术定稿",.77,3.34,11.6,.2,10,"muted",role="caption")
    # 2
    s=p("SECTION 01 // MOTIVATION & SYSTEM FOUNDATION","同一条上行链路，承载三种不同的时效需求",
        "Source: project requirements | Scenario motivation, not field deployment","RESEARCH MOTIVATION")
    card(s,.55,1.35,5.03,1.65,"巡检 / 搜救 / 极限运动","第一视角帮助远端理解现场。\n异常状态需要及时确认与控制。")
    card(s,.55,3.25,5.03,1.65,"矛盾一：大帧与小包竞争","平均利用率未满，不代表短时无排队。\n告警不应排在整帧视频之后。","soft")
    card(s,.55,5.15,5.03,1.65,"矛盾二：画面完整性门槛","分片中任一缺失，就达不到整帧交付条件。\n用源字节换冗余，必须守住总预算。")
    rect(s,5.83,1.35,6.95,5.45)
    flow(s,[("现场AR端","第一视角 / 遥测"),("公网Relay","房间转发"),("远程观看端","视频 / 字幕")],6.02,1.65,6.57,1.0)
    for i,(label,detail,fill) in enumerate([
        ("视觉连续性","允许截止丢弃过时帧；关注有效FPS与FLR。","soft"),
        ("控制紧迫性","关注P95/P99与最大等待；不等同于真实1 kHz心率。","white"),
        ("语义可靠性","按需云问答与失败处理；不设实时推理SLA。","soft")]):
        compact(s,6.03,3.0+i*1.08,6.55,.83,label,detail,fill)
    # 3
    s=p("SECTION 01 // EDGE–CLOUD PROTOTYPE","本地检测与云端问答分工，无人像HUD展示叠加",
        "Source: ar_overlay.py, brain_api.py, glasses_main.py, relay_server.py | Existing code","EXISTING SOFTWARE PROTOTYPE")
    card(s,.55,1.35,5.03,1.65,"本地快通道","YOLOv8n检测；不可用时尝试Haar。\nOpenCV绘制框选与系统状态。")
    card(s,.55,3.25,5.03,1.65,"云端慢通道","GLM视觉问答、字幕与本地TTS。\n429/1113仅文本回退，无指数退避。","soft")
    card(s,.55,5.15,5.03,1.65,"公网房间Relay","客户端出站注册，按房间转发。\n非P2P打洞；完整双向指挥仍待集成。")
    image(s,ROOT/"docs"/"stage2_results"/"stage2_hud_preview.png",5.83,1.35,6.95,4.45,True,"hud")
    txt(s,"离线合成HUD；95 bpm为模拟值。\n仅作界面与遥测展示，不作为实时推理性能证据。",
        6.02,6.05,6.57,.65,12.5,"muted")
    # 4
    s=p("SECTION 01 // HETEROGENEOUS TRAFFIC MODEL","20 B视频头与11 B遥测包属于不同协议",
        "Source: protocol.py, config.py, versions/v1.1_watch/gtp.py and telemetry.py","SOURCE-CODE PARAMETER AUDIT")
    fields=[("magic","2 B"),("frame_id","4 B"),("total","2 B"),("seq","2 B"),("length","2 B"),("ts_ms","8 B")]
    for i,(name,size) in enumerate(fields):
        xx=.55+i*2.08
        rect(s,xx,1.35,1.83,.76,"soft")
        txt(s,name,xx+.1,1.45,1.63,.24,12.5,"ink",True)
        txt(s,size,xx+.1,1.80,1.63,.22,11.5,"muted")
    txt(s,"视频头 !2sIHHHQ：20 B，大端序；GTP遥测：8 B头 / 1 B心率载荷 / 2 B CRC。",.7,2.35,11.9,.42,13,"blue",True)
    table(s,["流量","生产参数 / 路径","本轮实验条件","关注指标"],[
        ["GTP遥测 / 控制","11 B；1 Hz采样与增量节流；默认本地桥接","64 B载荷 × 1 kHz；线上92 B","P99 / Max / SD"],
        ["JPEG视频","默认15 fps，Q55，缩放0.5；VR分片","20 fps；50,000 B；显式37片","FLR / 有效FPS / 积压"],
        ["云端GLM事务","按需可靠请求；视频与文本接口不同","未纳入共享FIFO；未实测云时延","事务失败 / 服务时延"]],.55,3.02,12.23,2.55,
        widths=[1.8,4.0,4.3,2.1],size=11.5)
    compact(s,.55,5.95,12.23,.85,"压力条件必须单列","10 Mbps共享瓶颈；5 ms传播独立计入；控制流0.736 Mbps，总平均利用率90.20%。","soft")
    # 5
    s=p("SECTION 02 // BASELINE PROTOCOL AUDIT","显式MTU-safe分片，把恢复控制权交回应用层",
        "Source: protocol.py + experiments/round1_baseline_eval.py | IPv4 MTU1500 / DF=0 assumed")
    formula(s,"mtu",.55,1.35,5.03,2.05)
    table(s,["设置","应用N","模型中的IP分片"],[
        ["默认60,000 B","1","34"],
        ["显式1,400 B","37","每包不再IP分片"]],.55,3.73,5.03,1.38,widths=[2.6,.8,1.6],numeric={1},size=11)
    txt(s,"50000 B没有超过65507 B UDP载荷上限。\n风险来自路径MTU；PMTU/DF不允许时也可能发送失败。",
        .72,5.55,4.69,.85,12.5,"body")
    rect(s,5.83,1.35,6.95,2.52)
    txt(s,"默认大UDP：应用层只有一个报文",6.02,1.53,6.57,.3,14.5,"ink",True,"card_title")
    for row in range(2):
        for col in range(17):
            rect(s,6.05+col*.38,2.08+row*.47,.30,.28,"red_bg","red")
    txt(s,"假设IPv4 MTU1500且允许分片：34个IP片。\n任一片丢失都会阻止完整UDP重组。",6.02,3.17,6.57,.52,12.5,"red")
    card(s,5.83,4.12,6.95,2.68,"显式应用分片：37个可编号源片",
         "前36片：每片线上1428 B；末片：368 B。\n整帧线上51,776 B；20 fps对应8.28416 Mbps。\n后续XF校验包也是1428 B，开销显式入账。","soft")
    # 6
    s=p("SECTION 02 // FRAME FRAGILITY AMPLIFICATION","2%分片擦除，被放大为约一半视频帧不可用",
        "Source: experiments/round1_baseline_eval.py | 27,000 frames, IID erasures, real JPEG decode")
    formula(s,"fragility",.55,1.35,5.03,1.22)
    a=[r for r in r1["experiment_1a"] if r["scenario"]=="mtu_safe_app"]
    table(s,["丢包p","理论FLR","实测FLR","有效FPS"],[
        [f'{r["p"]:.1%}',f'{r["theory_flr"]:.2%}',f'{r["measured_flr"]:.2%}',f'{r["effective_fps_20"]:.2f}'] for r in a],
        .55,2.82,5.03,2.96,numeric={0,1,2,3},size=10.5,row_tints={4:"bad"})
    txt(s,"每点1,000帧；误差条为95% Wilson区间。\n接收程序收齐分片后才解码；并非所有JPEG解码器都不能部分显示。",
        .72,5.98,4.69,.82,12,"muted")
    image(s,EXP/"fig1_baseline_fragility.png",5.83,1.35,6.95,3.15)
    card(s,5.83,4.75,6.95,2.05,"N=37，p=2%：54.50%实测坏帧",
         "理论52.65%；有效帧率仅9.10 fps。\nN=34是MTU假设下的IP模型，不能写成实网抓包结果。","red_bg","red")
    # 7
    s=p("SECTION 02 // FIFO MICRO-BURST BLOCKING","平均负载90.20%，小告警仍可能等待整帧排空",
        "Source: experiments/round1_baseline_eval.py | Shared FIFO DES, 10 Mbps, control 1 kHz")
    formula(s,"fifo",.55,1.35,5.03,1.65)
    baseline=m["S1_burst_fifo"]
    stats=[("Mean","mean_ms"),("P50","p50_ms"),("P95","p95_ms"),("P99","p99_ms"),("Max","max_ms"),("Jitter SD","jitter_sd_ms")]
    table(s,["控制包排队","ms"],[[label,f'{baseline[key]:.3f}'] for label,key in stats],
        .55,3.25,5.03,2.5,widths=[3,2],numeric={1},row_tints={3:"bad"},size=11)
    txt(s,"17.16 ms忽略控制负载；18.50 ms保留控制负载。\n排队不含5 ms传播，也不含采集、编码和显示。",.72,6.06,4.69,.68,12,"muted")
    image(s,EXP/"fig2_baseline_microburst_queue.png",5.83,1.35,6.95,3.15)
    card(s,5.83,4.75,6.95,2.05,"峰值51.84 kB / P99 40.95 ms",
         "每50 ms集中注入一帧；服务时间约41.42 ms。\n当前GTP默认本地桥接；共享上行是构建的压力模型。","red_bg","red")
    # 8
    s=p("SECTION 03 // PACING & NON-PREEMPTIVE PRIORITY","三处机制协同：整形入队、隔离服务、补偿擦除",
        "Source: experiments/round2_pacing_priority_eval.py + round3_fec_adaptation_eval.py","EXPERIMENTAL STACK / NOT INTEGRATED")
    flow(s,[("发送端","JPEG质量 / Pacer"),("瓶颈端","高低双队列 / 单服务"),("接收端","XF组恢复 / 截止交付")],.55,1.35,12.23,1.05)
    for i,(head,body) in enumerate([
        ("1 发送端整形","减少单帧集中注入的字节尖峰。\n以真实包长递推工作量；不改变信道损失模型。"),
        ("2 双队列隔离","高优不等待队列中的其余视频片。\n非抢占当前分片；不保证高优无限负载可用。"),
        ("3 编码预算分配","选择JPEG质量与组长，源片与校验片一起入账。\n恢复器只使用收到的VR/XF字节。")]):
        card(s,.55+4.16*i,2.80,3.91,2.28,head,body,"soft")
    rect(s,.55,5.46,12.23,1.34)
    txt(s,"闭环尚待集成：",.75,5.64,2.0,.28,14.5,"ink",True,"card_title")
    txt(s,"接收反馈 → 丢包估计 / 迟滞 → 源码率与冗余选择。\n本轮使用理想估计；没有把实验调度器、XF或反馈算法合入生产主程序。",
        2.9,5.64,9.63,.90,12.5,"muted")
    # 9
    s=p("SECTION 03 // NON-PREEMPTIVE PRIORITY MODEL","控制包等待缩至单片剩余服务时间，而非整帧",
        "Source: experiments/round2_pacing_priority_eval.py | Strict priority DES + low-load phase probes")
    formula(s,"priority",.55,1.35,5.03,1.65)
    formula(s,"priority_mean",.55,3.25,5.03,.82)
    table(s,["低负载优先级均值","ms"],[
        ["服务区间积分理论",f'{r2["theory"]["priority_low_load_theory_mean_ms"]:.6f}'],
        ["200,000相位探针",f'{r2["theory"]["priority_probe_mean_ms"]:.6f}']],.55,4.32,5.03,1.12,
        widths=[3.3,1.7],numeric={1},size=11,row_tints={1:"good"})
    txt(s,"无先行高优积压时，受单片服务时间约束。\n一般式还需叠加先行高优服务；极端负载可能使视频饥饿。",
        .72,5.85,4.69,.85,12,"body")
    rect(s,5.83,1.35,6.95,3.25)
    compact(s,6.05,1.65,2.45,.95,"Q_high","控制 / 告警","green_bg","green")
    compact(s,6.05,2.95,2.45,.95,"Q_low","视频分片","soft")
    txt(s,"→",8.65,2.17,.3,.35,18,"blue",True,"arrow")
    txt(s,"→",8.65,3.20,.3,.35,18,"blue",True,"arrow")
    compact(s,9.15,2.25,3.36,1.05,"单服务出口","完成当前包后再选择","white")
    txt(s,"严格高优先；禁止中途抢占正在发送的视频片。",6.03,4.08,6.55,.33,12.5,"muted")
    card(s,5.83,4.85,6.95,1.95,"本负载实测：P99 1.126 ms / Max 1.139 ms",
         "每一次低优发送前，高优队列都已清空。\n一般高优等待并非无条件小于1.1424 ms。","green_bg","green")
    # 10
    s=p("SECTION 03 // FRAME-LEVEL PACKET PACING","短尾片与控制负载，让积压阈值发生可解释偏移",
        "Source: experiments/round2_pacing_priority_eval.py | Exact Lindley recurrence, actual packet sizes")
    formula(s,"pacing",.55,1.35,5.03,1.85)
    formula(s,"capacity_shift",.55,3.45,5.03,1.65)
    txt(s,"递推用字节容量；最后一片仅368 B。\n最大积压可能在第36片，不一定发生在末片。",
        .72,5.55,4.69,.85,12.5,"body")
    table(s,["α","视频精确峰值 kB","含控制峰值 kB"],[
        [f'{a:.2f}',f'{m[f"S2_pacing_{a:g}_fifo"]["video_only_exact_peak_kB"]:.3f}',
         f'{m[f"S2_pacing_{a:g}_fifo"]["peak_buffer_kB"]:.3f}'] for a in [.5,.6,.7,.8,.85,.9,.92,.95]],
        5.83,1.35,6.95,3.50,widths=[1,2.4,2.4],numeric={0,1,2},size=11,
        row_tints={4:"bad",6:"good",7:"good"})
    card(s,5.83,5.10,6.95,1.70,"α=.85：纯视频单包尺度，但混合流仍有4.927 kB",
         "加入控制流后，视频可用容量下降。\n0.9125是流体平均速率边界，仍需离散包实验核验。","soft")
    # 11
    s=p("SECTION 03 // ROUND 2 EXPERIMENTAL RESULTS","步进削峰与优先级降尾时延，可分别观察与验证",
        "Source: experiments/round2_pacing_priority_eval.py | 13 schemes × 2,000 identical control arrivals")
    big_figure(s,"fig3_round2_pacing_priority.png")
    triples(s,[("积压：51.840 → 1.520 kB","α=.92/.95；降低97.07%","green_bg","green"),
               ("P99：40.949 → 1.126 ms","α=.85 + Priority；降低97.25%","green_bg","green"),
               ("α=.85峰值仍为4.927 kB","不能删除控制负载来满足预期","white","body")])
    # 12
    s=p("SECTION 03 // ABLATION & WORK CONSERVATION","相同输入下，Priority不改变总工作量；Pacing改变它",
        "Source: experiments/round2_scheme_metrics.csv | Peak includes residual service; all delays in ms")
    labels=["S1: Burst + FIFO","S2: Pacing .50 + FIFO","S2: Pacing .60 + FIFO","S2: Pacing .70 + FIFO",
            "S2: Pacing .80 + FIFO","S2: Pacing .85 + FIFO","S2: Pacing .90 + FIFO","S2: Pacing .92 + FIFO",
            "S2: Pacing .95 + FIFO","S3: Burst + Priority","S4: Pacing .85 + Priority",
            "Extension: .92 + Priority","Extension: .95 + Priority"]
    keys=["peak_buffer_kB","mean_ms","p50_ms","p95_ms","p99_ms","max_ms","jitter_sd_ms"]
    table(s,["方案","Peak kB","Mean","P50","P95","P99","Max","SD"],
        [[label]+[f'{r[k]:.3f}' for k in keys] for label,r in zip(labels,m.values())],
        .55,1.35,12.23,4.42,widths=[3.2,1.29,1.29,1.29,1.29,1.29,1.29,1.29],
        numeric=set(range(1,8)),size=10.5,row_tints={0:"bad",10:"good",11:"good",12:"good"})
    compact(s,.55,6.02,5.99,.78,"Pacing改变入队曲线","减少峰值积压；α增大可能延后视频完成。","soft")
    compact(s,6.79,6.02,5.99,.78,"Priority改变服务顺序","隔离控制等待；单独启用时峰值仍51.840 kB。","soft")
    # 13
    s=p("SECTION 04 // BLOCK XOR-FEC PROTOCOL EXTENSION","20 B的XF元数据，使短尾分片也能独立恢复",
        "Source: experiments/round3_fec_adaptation_eval.py | Experimental XF, not production VR support","BYTE-EXACT CODEC VERIFICATION")
    names=[("magic","2"),("frame_id","4"),("N","2"),("start","2"),("g_m","2"),("L","2"),("frame_B","4"),("G","2")]
    for i,(name,nb) in enumerate(names):
        xx=.55+i*1.56
        rect(s,xx,1.35,1.31,.82,"soft")
        txt(s,name,xx+.08,1.45,1.15,.22,11.5,"ink",True)
        txt(s,nb+" B",xx+.08,1.82,1.15,.22,10.5,"muted")
    txt(s,"实际格式 !2sIHHHHIH：20 B。源包沿用VR；新增XF能力需协议协商后集成。",.72,2.42,11.87,.42,12.5,"blue",True)
    formula(s,"xor",.55,3.10,5.03,1.66)
    card(s,.55,5.01,5.03,1.79,"右补零 → XOR → 按原帧长度裁剪",
         "校验载荷恒为1380 B，线上整包1428 B。\n元数据开销已计入；恢复不偷用发送端原文。","soft")
    rect(s,5.83,3.10,6.95,3.7)
    bits=[("D1","0110 1011","white"),("D2","1010 0101","white"),
          ("D3 [ERASED]","???? ????","red_bg"),("D4","1100 0011","white"),
          ("Parity P","0110 0010","green_bg")]
    for i,(label,value,fill) in enumerate(bits):
        rect(s,6.05,3.32+i*.57,6.51,.43,fill)
        txt(s,label,6.18,3.39+i*.57,2.35,.26,11.5,"red" if i==2 else "body",True)
        txt(s,value,9.10,3.39+i*.57,3.23,.26,11.5,"green" if i==4 else "body",True,align=PP_ALIGN.RIGHT)
    txt(s,"恢复后D3：0110 1111。示意8 bit；实际块长1380 B。",6.05,6.35,6.51,.25,10,"muted",role="caption")
    # 14
    s=p("SECTION 04 // XOR RECOVERY PROBABILITY","末组按实际长度建模，恢复率与字节级实验相符",
        "Source: experiments/round3_fec_adaptation_eval.py | 36,000 frames; 95% Wilson intervals")
    formula(s,"fec",.55,1.35,5.03,1.85)
    formula(s,"fec_group",.55,3.45,5.03,.90)
    txt(s,"源片全到，校验可丢；或一片源擦除且校验到达。\n不同组可同时修复；同组两片总擦除无法恢复。",
        .72,4.78,4.69,.83,12.5,"body")
    compact(s,.55,6.03,5.03,.77,"概率枚举与实际恢复双重核验","不只抽样成功率：恢复JPEG后逐字节比较。","soft")
    table(s,["配置 / 固定N=37","理论FLR","实测FLR","实测FPS"],[
        [("无FEC" if not r["G"] else f'G={r["G"]}, K={r["K"]}'),
         f'{r["theory_flr"]:.2%}',f'{r["measured_flr"]:.2%}',f'{r["effective_fps"]:.2f}']
        for g in [0,8,6,4] for r in r3["experiment_3a"] if r["G"]==g and r["p"]==.02],
        5.83,1.35,6.95,2.24,widths=[2.5,1.5,1.5,1.4],numeric={1,2,3},size=11,row_tints={0:"bad",3:"good"})
    card(s,5.83,3.84,6.95,2.96,"G=4：坏帧51.90% → 3.90%，FPS 9.62 → 19.22",
         "2%独立无线擦除；每点1000帧。\n36点中35个理论值位于逐点95% Wilson区间。\nG=6实测恰为5.00%，不改写成必然低于5%。","green_bg","green")
    # 15
    s=p("SECTION 04 // JPEG RATE–DISTORTION CALIBRATION","降低源字节换出冗余，避免静态FEC超预算",
        "Source: experiments/round3_fec_adaptation_eval.py | One original 512×384 texture, ideal IID model")
    table(s,["Q","JPEG B","N","线上B/帧","Mbps","PSNR dB"],[
        [r["quality"],f'{r["jpeg_bytes"]:,}',r["N"],f'{r["source_wire_bytes"]:,}',
         f'{r["source_wire_mbps"]:.3f}',f'{r["psnr_db"]:.3f}'] for r in r3["source_calibration"]],
        .55,1.35,6.95,4.18,widths=[.6,1.5,.6,1.5,1.2,1.3],numeric=set(range(6)),size=10.5,row_tints={3:"bad",0:"good",1:"good"})
    txt(s,"PSNR相对原始未压缩像素，不是相对已损JPEG。\n高频噪声画面整体PSNR偏低，不外推为真实巡检图主观无损。\nQ55含16 B合法COM，以保持原50,000 B基准。",
        .72,5.88,6.61,.88,12.5,"muted")
    card(s,7.75,1.35,5.03,1.76,"静态冗余的账本代价",
         "37源片 + 10校验片：包数超额27.03%。\n视频10.569 + 控制0.736：总需求11.305 Mbps。","red_bg","red")
    formula(s,"congestion",7.75,3.36,5.03,1.55)
    card(s,7.75,5.16,5.03,1.64,"预算稀释：模型，不是Tail-Drop实测",
         "按期望限流；每帧不保证恰好37包。\n另外保留无惩罚的纯无线理论结果。","soft")
    # 16
    s=p("SECTION 04 // JOINT SOURCE–CHANNEL ALLOCATION","离散候选内最大化交付收益，不强行填满37包",
        "Source: experiments/round3_fec_adaptation_eval.py | Ideal p-hat=p; score=PSNR × delivery")
    formula(s,"joint",.55,1.35,12.23,1.15)
    joint=[r for r in r3["experiment_3b"] if r["strategy"]=="joint_adaptation"]
    table(s,["无线p","Q*","G*","N","K","总包数","线上Mbps","实测FPS"],[
        [f'{r["wireless_p"]:.1%}',r["quality"],r["G"] or "无FEC",r["N"],r["K"],r["total_packets"],
         f'{r["offered_wire_mbps"]:.3f}',f'{r["effective_fps"]:.2f}'] for r in joint],
        .55,2.75,12.23,3.72,widths=[1.1,.8,1.1,.8,.8,1.2,1.8,1.6],numeric={0,1,3,4,5,6,7},
        size=10.5,row_tints={i:"good" for i in range(len(joint))})
    txt(s,"无FEC候选另取K=0；上式针对有限G。PSNR×交付率是效用评分，非标准视频PSNR；未实现真实丢包估计器。",
        .67,6.62,11.99,.18,9.5,"muted",role="caption")
    # 17
    s=p("SECTION 04 // ROUND 3 EXPERIMENTAL RESULTS","守住预算的联合分配，比盲目加冗余更有效",
        "Source: experiments/round3_fec_adaptation_eval.py | 36,000 wireless + 39,000 budget trials")
    big_figure(s,"fig4_round3_fec_adaptation.png")
    cards=[]
    for loss in [.02,.05,.10]:
        group={r["strategy"]:r for r in r3["experiment_3b"] if r["wireless_p"]==loss}
        cards.append((f'p={loss:.0%}：联合 {group["joint_adaptation"]["effective_fps"]:.2f} fps',
                      f'无FEC {group["baseline"]["effective_fps"]:.2f} / 静态 {group["naive_static_fec"]["effective_fps"]:.2f} fps',
                      "green_bg","green"))
    triples(s,cards)
    # 18
    s=p("SECTION 05 // RELAY KEEPALIVE & CASCADE MODEL","8秒保活与树形规模，都是带条件的工程模型",
        "Source: relay_server.py + RFC 4787 §4.3 | Public relay implemented; cascade not implemented","CONDITIONAL SCALE MODEL")
    formula(s,"nat_tree",.55,1.35,5.99,1.25)
    formula(s,"relay",6.79,1.35,5.99,1.25)
    card(s,.55,2.85,5.99,2.42,"出站注册 + 房间转发，不是P2P打洞",
         "HBT每8秒；服务端TTL为30秒。\n简化保活界限忽略抖动；真实NAT映射寿命未测。\n无STUN/ICE协商；不能保证任意网络保持映射。","soft")
    card(s,6.79,2.85,5.99,2.42,"1 Gbps理想出口约120路，并非并发实测",
         "使用80%出口预算，约96路；125路只对应8 Mbps粗算。\n完整K叉树有K的H次方叶子，但每节点仍付复制带宽。\n万级并发与标准SFU均未实现、未验收。","soft")
    formula(s,"nat_guard",.55,5.52,12.23,.83)
    txt(s,"m为连续失败次数、J为调度余量；叶子数增长不消除逐跳带宽、故障与时延成本。",
        .7,6.60,11.93,.20,10,"muted",role="caption")
    # 19
    s=p("SECTION 05 // THREATS TO VALIDITY & INTEGRATION","模型可复现，仍须经过有限队列与实网验证",
        "Source: experiments/round1_baseline_eval.py / round2_pacing_priority_eval.py / round3_fec_adaptation_eval.py","THREATS TO VALIDITY / NEXT LAB")
    table(s,["有效性威胁","本轮边界"],[
        ["信道分布","独立擦除；未含相关突发、MAC重试与时变容量"],
        ["控制流","64 B、1 kHz压力包；并非原心率实际速率"],
        ["缓冲区","无限队列DES；预算稀释不等价于Tail-Drop"],
        ["图像与评分","单张高频纹理；效用评分非序列PSNR"],
        ["反馈与时钟","理想丢包估计；未测同步、CPU与编码延迟"]],.55,1.35,5.99,3.91,
        widths=[1.5,4.5],size=11)
    card(s,.55,5.51,5.99,1.29,"保留可回退旧模式，再逐步替换",
         "VR/XF能力协商、版本、截止时间、资源限额均需定义。","soft")
    steps=[
        ("01 协议兼容","protocol.py / display_main.py：身份、校验、尾片与截止交付。"),
        ("02 真实调度","glasses_main.py / 出口：Pacer实发间隔、有界双队列与高优限额。"),
        ("03 有限瓶颈","namespace/veth、rate、netem limit；区分随机擦除和溢出drop。"),
        ("04 反馈与实机","丢包估计迟滞、BLE/Wi-Fi/4G、时钟同步与CPU时间。")]
    for i,(head,body) in enumerate(steps):
        compact(s,6.79,1.35+i*1.40,5.99,1.15,head,body,"soft" if i%2==0 else "white")
    # 20
    s=p("SECTION 05 // IMPLEMENTATION EVOLUTION","v2.0是目标集成栈，实验成果与已发布功能分开",
        "Source: production code + experiments/round1_baseline_eval.py / round2_pacing_priority_eval.py / round3_fec_adaptation_eval.py","ENGINEERING STATUS")
    table(s,["阶段","已实现或已验证","仍需完成"],[
        ["v1.0 基础软件原型","JPEG / VR分片重组 / UDP房间中继","真实眼镜射频与现场验收"],
        ["v1.1 双通道与遥测抽象","本地检测 / 云问答 / GTP 11 B；模拟与标准BLE接口","不声称GT5已打通；补齐失败与资源策略"],
        ["v2.0 目标通信栈","实验隔离验证Pacer、Priority、XF与联合分配","协议协商、主程序集成、反馈与有限队列实网验证"]],.55,1.35,12.23,2.82,
        widths=[2,5.1,5.1],size=11.5,row_tints={2:"good"})
    for i,(head,body) in enumerate([
        ("可运行的原型","图传与界面有实际软件路径。\n未把历史截图冒充网络性能实测。"),
        ("可解释的模型","残余服务、工作量递推、末组概率。\n不隐藏α=.85的混合流峰值。"),
        ("可追溯的证据","固定seed、源码哈希、原始CSV。\n所有大图由已有结果直接生成。")]):
        card(s,.55+4.16*i,4.55,3.91,2.25,head,body,"soft")
    # 21
    s=p("BACKUP // REPRODUCIBILITY & BOUNDARY COVERAGE","531项边界检查与20万相位积分，提供独立核验",
        "Source: round2_pacing_priority_eval.py + round3_fec_adaptation_eval.py | Deterministic checks","BACKUP / VERIFICATION DETAILS")
    th=r2["theory"]
    probe_rows=[
        ["FIFO Mean",th["fifo_theory_mean_ms"],th["fifo_probe_mean_ms"]],
        ["FIFO P50",th["fifo_theory_p50_ms"],th["fifo_probe_p50_ms"]],
        ["FIFO P95",th["fifo_theory_p95_ms"],th["fifo_probe_p95_ms"]],
        ["FIFO P99",th["fifo_theory_p99_ms"],th["fifo_probe_p99_ms"]],
        ["Priority Mean",th["priority_low_load_theory_mean_ms"],th["priority_probe_mean_ms"]]]
    table(s,["低负载指标 / ms","理论","相位探针"],
        [[r[0],f'{r[1]:.6f}',f'{r[2]:.6f}'] for r in probe_rows],.55,1.35,5.99,2.65,
        widths=[2.4,1.8,1.8],numeric={1,2},size=11,row_tints={4:"good"})
    card(s,.55,4.25,5.99,2.55,"20万均匀相位：确定性数值积分对标",
         "FIFO分位数误差小于0.0003 ms。\n与保留1 kHz控制负载的18.502 ms均值不能混用。\n不是宣称对真实网络或任意分布完成统计收敛证明。","soft")
    n=37
    single=sum(n+math.ceil(n/g) for g in [4,6,8])
    double=sum(sum(math.comb(min(g,n-first)+1,2) for first in range(0,n,g)) for g in [4,6,8])
    matrix=[["每个源/校验单擦除",single],["同组任意两擦除失败",double],["跨组 / 全校验丢失",6],
            ["短尾 / 零字节边界",6],["组概率模式全枚举",8],["混帧拒绝",1]]
    assert sum(r[1] for r in matrix)==r3["codec_selfchecks"]==531
    table(s,["编解码检查类别","项数"],matrix+[["合计",531]],6.79,1.35,5.99,3.36,
        widths=[4.2,1.7],numeric={1},size=11.5,row_tints={6:"good"})
    card(s,6.79,4.96,5.99,1.84,"成功帧必须通过真实字节恢复与JPEG解码",
         "Round 3共75,000帧；并非只抽一个成功/失败随机变量。\n36个理论点中35个位于逐点95% Wilson区间。","green_bg","green")
    # 22
    s=p("CONCLUSION // TWO FAILURE MODES, THREE COMPLEMENTARY TOOLS","在明确假设内，时延与可恢复性都获得可量化改善",
        "Source: experiments/round1_summary.json, round2_summary.json, round3_summary.json","CONCLUSIONS / Q&A")
    table(s,["问题","基线","优化后","条件"],[
        ["控制P99排队","40.949 ms","1.126 ms","α=.85 + Priority；同一2000包到达序列"],
        ["瞬时峰值积压","51.840 kB","1.520 kB","α=.92/.95；保留控制负载"],
        ["2%擦除下有效FPS","9.38 fps","19.70 fps","联合Q30、G4；严格包槽预算；独立稀释模型"]],.55,1.35,12.23,2.26,
        widths=[2.1,1.6,1.6,6.9],numeric={1,2},size=11.5,row_tints={0:"good",1:"good",2:"good"})
    card(s,.55,3.98,5.99,2.82,"答辩主线：机制分工，而非一个万能算法",
         "Pacing削减入队尖峰；Priority保护控制服务。\n分组XOR补偿擦除；降低JPEG源码率为冗余留预算。\n结果不外推为现场SLA、万级并发或主观无损。","soft")
    card(s,6.79,3.98,5.99,2.82,"感谢聆听 · Questions & Discussion",
         "可追问：UDP与TCP、MTU假设、残余服务上界。\n可复现：3轮脚本、JSON、CSV与4张原始高清图。\n下一步：主程序集成 + 有限队列 + 实机弱网测试。","white")


def validate(prs,output):
    assert len(prs.slides)==22
    check={"slides":22,"canvas_inches":[W,H],"background":"#F8F9FA",
           "formulae":{},"embedded_images":IMAGES,"geometry_errors":[],"leaf_overlaps":[]}
    for index,slide in enumerate(prs.slides,1):
        assert str(slide.background.fill.fore_color.rgb)==COLORS["paper"]
        leaves=[]
        for shape in slide.shapes:
            x,y,w,h=[v/914400 for v in [shape.left,shape.top,shape.width,shape.height]]
            if shape.left<0 or shape.top<0 or x+w>13.0+.001 or y+h>7.3+.001:
                check["geometry_errors"].append([index,shape.name,[x,y,w,h]])
            role=shape.name.split("_")[0]
            if role not in ["panel","line"]:
                leaves.append((shape.name,x,y,w,h))
        for i,a in enumerate(leaves):
            for b in leaves[i+1:]:
                dx=min(a[1]+a[3],b[1]+b[3])-max(a[1],b[1])
                dy=min(a[2]+a[4],b[2]+b[4])-max(a[2],b[2])
                if dx>.015 and dy>.015:
                    check["leaf_overlaps"].append([index,a[0],b[0],round(dx*dy,4)])
    assert not check["geometry_errors"],check["geometry_errors"]
    assert not check["leaf_overlaps"],check["leaf_overlaps"]
    for key,path in FORMULAS.items():
        with Image.open(path) as im:
            assert im.mode=="RGBA" and im.getextrema()[3][0]==0
            assert abs(im.info["dpi"][0]-300)<.01
            check["formulae"][key]={"path":str(path),"size":list(im.size),"transparent":True,"dpi":300}
    with zipfile.ZipFile(output) as z:
        media={hashlib.sha256(z.read(n)).hexdigest() for n in z.namelist() if n.startswith("ppt/media/")}
        for name in ["fig1_baseline_fragility.png","fig2_baseline_microburst_queue.png",
                     "fig3_round2_pacing_priority.png","fig4_round3_fec_adaptation.png"]:
            path=EXP/name
            assert Image.open(path).size==(4200,1620)
            assert hashlib.sha256(path.read_bytes()).hexdigest() in media
        assert hashlib.sha256((ROOT/"docs"/"stage2_results"/"stage2_hud_preview.png").read_bytes()).hexdigest() in media
        portrait=ROOT/"full_hud_preview.jpg"
        if portrait.exists():
            assert hashlib.sha256(portrait.read_bytes()).hexdigest() not in media
        for name in z.namelist():
            if name.startswith("ppt/slides/") and name.endswith(".xml"):
                data=z.read(name)
                assert not any(s in data for s in [b"<a:outerShdw",b"<a:innerShdw",b"<a:glow",b"<a:scene3d",b"<a:sp3d",b"<a:gradFill"])
    assert all(i["aspect_error"]<1e-8 for i in IMAGES)
    # PPT uses integer EMUs: bound relative rounding error, especially for wide,
    # very short formula strips. This does not permit visible aspect distortion.
    assert all(i["actual_emu_aspect_error"]/(i["pixels"][0]/i["pixels"][1])<1e-5 for i in IMAGES)
    check["source_figures_losslessly_embedded"]=True
    check["no_shadow_glow_or_3d"]=True
    check["portrait_hud_excluded"]=True
    return check


def office_check(output,preview_dir):
    """Native PowerPoint render and real font/cell-bound checks on Windows.

    subprocess argument arrays avoid shell interpolation. The only inserted
    values are literal local paths with PowerShell single quotes escaped.
    """
    executable=shutil.which("powershell") or shutil.which("pwsh")
    if sys.platform!="win32" or not executable:
        return {"status":"not_available","reason":"Native PowerPoint COM requires Windows"}
    preview_dir.mkdir(parents=True,exist_ok=True)
    deck=str(output).replace("'","''")
    folder=str(preview_dir).replace("'","''")
    command=r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
$app=New-Object -ComObject PowerPoint.Application
try {
  $pres=$app.Presentations.Open('__DECK__',$true,$false,$false)
  $pres.Export('__DIR__','JPG',1600,900)
  $issues=@()
  for($i=1;$i -le $pres.Slides.Count;$i++){
    foreach($sh in $pres.Slides.Item($i).Shapes){
      if($sh.HasTextFrame -eq -1 -and $sh.TextFrame.HasText -eq -1){
        $a=$sh.Height-$sh.TextFrame2.MarginTop-$sh.TextFrame2.MarginBottom
        $b=$sh.TextFrame2.TextRange.BoundHeight
        if($b -gt $a+1.5){$issues += [pscustomobject]@{Page=$i;Item=$sh.Name;Text=$sh.TextFrame.TextRange.Text;Bound=$b;Available=$a}}
      }
      if($sh.HasTable -eq -1){
        for($r=1;$r -le $sh.Table.Rows.Count;$r++){
          for($c=1;$c -le $sh.Table.Columns.Count;$c++){
            $cell=$sh.Table.Cell($r,$c).Shape
            $a=$cell.Height-$cell.TextFrame2.MarginTop-$cell.TextFrame2.MarginBottom
            $b=$cell.TextFrame2.TextRange.BoundHeight
            if($b -gt $a+1.5){$issues += [pscustomobject]@{Page=$i;Item="Cell $r,$c";Text=$cell.TextFrame.TextRange.Text;Bound=$b;Available=$a}}
          }
        }
      }
    }
  }
  $result=[pscustomobject]@{status='rendered';slides=$pres.Slides.Count;render_size=@(1600,900);overflow_count=$issues.Count;issues=@($issues)}
  $pres.Close()
  $result | ConvertTo-Json -Depth 6 -Compress
} finally {$app.Quit()}
""".replace("__DECK__",deck).replace("__DIR__",folder)
    result=subprocess.run([executable,"-NoProfile","-NonInteractive","-Command",command],
                          capture_output=True,encoding="utf-8",errors="replace",timeout=90)
    if result.returncode:
        raise RuntimeError("PowerPoint QA failed: "+result.stderr)
    report=json.loads(result.stdout.strip().lstrip("\ufeff"))
    return report


def attach_notes(prs,r1,r2,r3):
    # Reuse verified spoken content; no execution of the older script's main().
    import build_final_presentation as old
    old.SLIDES.clear()
    old.make_qa()
    temporary=Presentation()
    old.build(temporary,r1,r2,r3)
    mapping=[[1],[2],[3],[4],[6],[7],[8],[9],[10],[11],[12],[13,14],
             [15],[16],[17],[18,20],[19],[21,22],[5,23],[24],[],[24]]
    for n,(slide,source_pages) in enumerate(zip(prs.slides,mapping),1):
        speech="\n\n".join(old.SLIDES[p-1]["speech"] for p in source_pages)
        if n==3:
            speech=("第一阶段软件原型包括JPEG图传、房间中继、本地YOLO或Haar检测，以及按需GLM问答、字幕和TTS。"
                    "右侧换成无人像的离线合成HUD，95 bpm为模拟值，只展示界面与遥测叠加，不是实时检测或云推理性能证据。"
                    "文本接口在429或1113错误时有备用模型回退；视觉接口没有相同回退，也未实现指数退避。"
                    "当前仍未声称真实眼镜或GT5心率已接通。")
        if not source_pages:
            speech="本页为答辩备查。531项由133个单擦除、377个同组双擦除、6个跨组/全校验丢失、6个短尾/零值边界、8个概率枚举和1个混帧拒绝构成。20万均匀相位是低负载服务积分的数值核对，不能代替真实网络测试或统计收敛性证明。"
        slide.notes_slide.notes_text_frame.text=(
            f'学术定稿第{n}/22页：{RECORDS[n-1]["title"]}\n\n{speech}\n\n'
            "口径：代码功能、仿真结果与演进设想分开；无P2P打洞、指数退避或万级并发已实现的声明。")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=ROOT/OUT_NAME)
    parser.add_argument("--skip-office-qa",action="store_true",help="Portable static checks only")
    args=parser.parse_args()
    ASSETS.mkdir(parents=True,exist_ok=True)
    r1,r2,r3=[json.loads((EXP/f"round{i}_summary.json").read_text(encoding="utf-8")) for i in [1,2,3]]
    for f,checksum in r1["source_sha256"].items():
        assert hashlib.sha256((ROOT/f).read_bytes()).hexdigest()==checksum,f
    for key,latex in LATEX.items():
        FORMULAS[key]=render_latex_to_png(latex,ASSETS/f"formula_{key}.png")
    assert struct.calcsize("!2sIHHHHIH")==20
    prs=Presentation()
    prs.slide_width,prs.slide_height=Inches(W),Inches(H)
    prs.core_properties.title="AIGlass AR通信架构设计与实验汇报 · Swiss Academic Grid"
    prs.core_properties.subject="课程设计软件原型与Round 1–3实验；22页学术定稿"
    prs.core_properties.author="AIGlass课程设计项目组"
    build(prs,r1,r2,r3)
    attach_notes(prs,r1,r2,r3)
    output=args.output.resolve()
    output.parent.mkdir(parents=True,exist_ok=True)
    prs.save(output)
    checks=validate(prs,output)
    if not args.skip_office_qa:
        print("PowerPoint: rendering all 22 slides and checking text/cell bounds...",flush=True)
        checks["office_qa"]=office_check(output,EXP/"academic_preview")
    else:
        checks["office_qa"]={"status":"skipped"}
    checks.update({"output":str(output),"output_sha256":hashlib.sha256(output.read_bytes()).hexdigest(),
                   "pages":RECORDS,"palette":COLORS,
                   "fonts":{"chinese_title":SERIF,"latin_title":"Georgia","body":SANS},
                   "input_sha256":{f"round{i}_summary.json":hashlib.sha256((EXP/f"round{i}_summary.json").read_bytes()).hexdigest()
                                   for i in [1,2,3]},
                   "academic_corrections":["No implemented GLM exponential backoff",
                                           "Public room relay, not UDP hole punching",
                                           "Actual single stream 8.28416 Mbps: ideal 120, not 125 viewers",
                                           "Tree capacity conditional; no tested 10k viewers",
                                           "XF !2sIHHHHIH is 20 B; GTP 11 B is whole HR packet, not header"]})
    (EXP/"academic_slides_validation.json").write_text(json.dumps(checks,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    assert checks["office_qa"].get("overflow_count",0)==0,checks["office_qa"]
    print(json.dumps({"pptx":str(output),"slides":len(prs.slides),"transparent_mathtext_assets":len(FORMULAS),
                      "geometry_errors":checks["geometry_errors"],"leaf_overlaps":checks["leaf_overlaps"],
                      "original_figures_losslessly_embedded":True,
                      "office_qa":checks["office_qa"]},ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
