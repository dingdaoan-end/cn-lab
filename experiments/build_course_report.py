"""Build the AIGlass course report from the supplied university template.

Uses frozen Round 1--3 results; never changes production code or reruns trials.
"""
from pathlib import Path
import sys, os, json, hashlib, csv, copy, zipfile, re
DEP = Path(os.environ['LOCALAPPDATA'])/'Temp'/'aiglass_report_deps'
sys.path.insert(0, str(DEP))
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
from PIL import Image
from lxml import etree
from latex2mathml.converter import convert
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_TAB_ALIGNMENT
from docx.enum.section import WD_SECTION_START
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.part import Part
from docx.opc.packuri import PackURI
from docx.opc.constants import RELATIONSHIP_TYPE as RT

ROOT=Path(__file__).resolve().parents[1]
EXP=ROOT/'experiments'; OUT=EXP/'course_report'; OUT.mkdir(exist_ok=True)
ASSET=OUT/'assets'; ASSET.mkdir(exist_ok=True)
TEMPLATE=Path(r'D:\Users\智科2401-2402课程报告模版.docx')
FINAL=ROOT/'AIGlass_AR通信架构设计与实验报告_课程报告.docx'
J={i:json.loads((EXP/f'round{i}_summary.json').read_text('utf-8')) for i in [1,2,3]}
doc=Document(TEMPLATE)
WIDTH=14.66
math_transform=etree.XSLT(etree.parse(r'C:\Program Files\Microsoft Office\root\Office16\MML2OMML.XSL'))
log=[]
from course_report_layout import configure_numbering, style_table, equation_table
EQUATIONS=[]

def font(run, size=12, east='宋体', bold=False):
    run.font.name='Times New Roman'; run.font.size=Pt(size)
    run.font.bold=bold; run.font.color.rgb=RGBColor(0,0,0)
    rpr=run._element.get_or_add_rPr(); rf=rpr.find(qn('w:rFonts'))
    if rf is None: rf=OxmlElement('w:rFonts');rpr.insert(0,rf)
    rf.set(qn('w:eastAsia'),east)
    return run

def p(text='',style=None,indent=True):
    a=doc.add_paragraph(style=style)
    a.paragraph_format.first_line_indent=Pt(24) if indent else Pt(0)
    a._p.get_or_add_pPr().get_or_add_ind().set(qn('w:firstLineChars'),'0')
    a.paragraph_format.line_spacing=1.5
    a.paragraph_format.space_before=Pt(0);a.paragraph_format.space_after=Pt(0)
    a.paragraph_format.widow_control=True
    font(a.add_run(text))
    log.append(text)
    return a

def heading(text,level=1):
    numbered=bool(re.match(r'^\d+(\.\d+)*\s+',text))
    text=re.sub(r'^\d+(\.\d+)*\s+','',text)
    a=p(text,f'Heading {level}',False)
    a.alignment=WD_ALIGN_PARAGRAPH.CENTER if level==1 else WD_ALIGN_PARAGRAPH.LEFT
    a.paragraph_format.keep_with_next=True
    a.paragraph_format.space_before=Pt(10 if level>1 else 0)
    a.paragraph_format.space_after=Pt(5 if level>1 else 12)
    a.paragraph_format.line_spacing=1.25
    if level==1:a.paragraph_format.page_break_before=True
    for r in a.runs: font(r,18 if level==1 else 14 if level==2 else 12,'黑体',True)
    pr=a._p.get_or_add_pPr()
    if numbered:
        if pr.numPr is not None:pr.remove(pr.numPr)
    else:pr.get_or_add_numPr().get_or_add_numId().val=0
    return a

def para_block(text):
    for line in text.strip().split('\n'):
        if line.strip():p(line.strip())

def caption(text,keep=False):
    a=p(text,indent=False);a.alignment=WD_ALIGN_PARAGRAPH.CENTER
    a.paragraph_format.line_spacing=1.25;a.paragraph_format.space_before=Pt(4);a.paragraph_format.space_after=Pt(5)
    a.paragraph_format.keep_with_next=keep
    for r in a.runs:font(r,12,'黑体')
    return a

def table(title,heads,rows,widths=None):
    p(f'{title.split(" ")[0]}列出了相应数据。') if False else None
    caption(title,True)
    t=doc.add_table(rows=1,cols=len(heads));t.autofit=False
    widths=widths or [WIDTH/len(heads)]*len(heads)
    t.alignment=1
    for c,w in zip(t.columns,widths):c.width=Cm(w)
    for i,txt in enumerate(heads):t.rows[0].cells[i].text=str(txt)
    for row in rows:
        cells=t.add_row().cells
        for i,txt in enumerate(row):cells[i].text=str(txt)
    for ri,row in enumerate(t.rows):
        trpr=row._tr.get_or_add_trPr()
        no=OxmlElement('w:cantSplit');trpr.append(no)
        if ri==0:trpr.append(OxmlElement('w:tblHeader'))
        for ci,cell in enumerate(row.cells):
            cell.width=Cm(widths[ci]);cell.vertical_alignment=1
            tcpr=cell._tc.get_or_add_tcPr()
            margins=OxmlElement('w:tcMar')
            for k,val in [('top',55),('bottom',55),('left',65),('right',65)]:
                e=OxmlElement('w:'+k);e.set(qn('w:w'),str(val));e.set(qn('w:type'),'dxa');margins.append(e)
            tcpr.insert_element_before(margins,'w:textDirection','w:tcFitText','w:vAlign','w:hideMark')
            for a in cell.paragraphs:
                a.paragraph_format.first_line_indent=Pt(0);a.paragraph_format.space_before=Pt(0);a.paragraph_format.space_after=Pt(0)
                a._p.get_or_add_pPr().get_or_add_ind().set(qn('w:firstLineChars'),'0')
                a.paragraph_format.line_spacing=1.15
                a.alignment=WD_ALIGN_PARAGRAPH.RIGHT if ci>0 and re.match(r'^[\d.+−-]',cell.text) else WD_ALIGN_PARAGRAPH.LEFT
                if ri==0:a.alignment=WD_ALIGN_PARAGRAPH.CENTER
                for r in a.runs:font(r,10.5,'宋体',ri==0)
    style_table(t)
    p('',indent=False).paragraph_format.line_spacing=.3
    return t

def equation(latex,number):
    t=equation_table(doc,latex,number,math_transform,convert,WIDTH)
    EQUATIONS.append((number,t))
    return t.cell(0,1).paragraphs[0]


def svg_picture(stem,title,width=WIDTH):
    """Native SVG in Office with a 300-dpi PNG fallback for older viewers."""
    png=ASSET/(stem+'.png');svg=ASSET/(stem+'.svg')
    a=p('',indent=False);a.alignment=WD_ALIGN_PARAGRAPH.CENTER
    a.paragraph_format.keep_with_next=True;a.paragraph_format.line_spacing=1
    sh=a.add_run().add_picture(str(png),width=Cm(width))
    if svg.exists():
        name=PackURI(f'/word/media/report_{stem}.svg')
        part=Part(name,'image/svg+xml',svg.read_bytes(),doc.part.package)
        rid=doc.part.relate_to(part,RT.IMAGE)
        blip=sh._inline.xpath('.//a:blip')[0]
        extlist=OxmlElement('a:extLst');ext=OxmlElement('a:ext');ext.set('uri','{96DAC541-7B7A-43D3-8B79-37D633B846F1}')
        node=etree.Element('{http://schemas.microsoft.com/office/drawing/2016/SVG/main}svgBlip',nsmap={'asvg':'http://schemas.microsoft.com/office/drawing/2016/SVG/main'})
        node.set(qn('r:embed'),rid);ext.append(node);extlist.append(ext);blip.append(extlist)
    caption(title)

def figsave(fig,stem):
    fig.savefig(ASSET/(stem+'.svg'),bbox_inches='tight')
    fig.savefig(ASSET/(stem+'.png'),dpi=300,bbox_inches='tight')
    plt.close(fig)

def diagrams():
    plt.rcParams.update({'font.family':['Microsoft YaHei','DejaVu Sans'],'font.size':10,'svg.fonttype':'path','axes.spines.top':False,'axes.spines.right':False})
    fig,ax=plt.subplots(figsize=(10,4.3));ax.set(xlim=(0,10),ylim=(0,4.3));ax.axis('off')
    boxes=[(.15,2.4,2.5,1.3,'眼镜端 / 摄像头\n采集 · JPEG · VR 分片'),(3.7,2.4,2.5,1.3,'公网中继\n房间注册 · UDP 转发'),(7.2,2.4,2.5,1.3,'显示端 / 指挥端\n重组 · 解码 · AR HUD'),(.15,.25,2.5,1.3,'本地快通道\nYOLOv8n / Haar'),(3.7,.25,2.5,1.3,'遥测桥接\n模拟 / BLE → GTP → HUD'),(7.2,.25,2.5,1.3,'云端慢通道\nGLM 文本 / 视觉调用')]
    for x,y,w,h,txt in boxes:
        ax.add_patch(FancyBboxPatch((x,y),w,h,boxstyle='round,pad=0.03',fc='#f8f9fa',ec='#334155',lw=1));ax.text(x+w/2,y+h/2,txt,ha='center',va='center')
    for x1,y1,x2,y2 in [(2.7,3.05,3.6,3.05),(6.25,3.05,7.1,3.05),(1.4,1.6,1.4,2.3),(5,1.6,8.4,2.3),(8.45,2.3,8.45,1.6)]:
        ax.annotate('',(x2,y2),(x1,y1),arrowprops={'arrowstyle':'->','color':'#334155','lw':1.3})
    figsave(fig,'architecture')
    fig,ax=plt.subplots(figsize=(10,4.5));ax.axis('off');ax.set(xlim=(0,10),ylim=(0,4.5))
    stages=['原始图像\n选择 JPEG Q','源分片 + XOR\n预算 N+K ≤ 37','帧内 Pacing\n逐片安排时刻','瓶颈双队列\n高优控制优先','接收恢复\n重组与解码']
    for i,txt in enumerate(stages):
        x=.1+i*2;ax.add_patch(FancyBboxPatch((x,2.6),1.7,1.3,boxstyle='round,pad=.04',fc='#f1f5f9',ec='#334155'));ax.text(x+.85,3.25,txt,ha='center',va='center')
        if i<4:ax.annotate('',(x+1.96,3.25),(x+1.74,3.25),arrowprops={'arrowstyle':'->','lw':1.3})
    ax.plot([9,9,.9,.9],[2.45,2.1,2.1,2.4],color='#334155',lw=1.2)
    ax.annotate('',(.9,2.5),(.9,2.2),arrowprops={'arrowstyle':'->','lw':1.2})
    ax.text(5,1.85,'丢包估计反馈闭环（拟集成）；实验使用理想丢包估计',ha='center')
    ax.text(5,.7,'以上整形、调度、纠错与自适应仅在 experiments 中验证\n生产主程序尚未接入，协议与部署节点仍需联合联调',ha='center',linespacing=1.6)
    figsave(fig,'pipeline')
    fig,ax=plt.subplots(figsize=(10,3.2));ax.axis('off');ax.set(xlim=(0,10),ylim=(0,3.2))
    for i,(name,data) in enumerate([('D0','1011'),('D1','0110'),('D2（擦除）','????'),('D3','1100'),('P = XOR','1000')]):
        x=.15+i*2;ax.add_patch(FancyBboxPatch((x,1.5),1.65,1.1,boxstyle='round,pad=.03',fc='#fff' if i!=2 else '#fef2f2',ec='#334155'));ax.text(x+.825,2.27,name,ha='center');ax.text(x+.825,1.8,data,ha='center',fontfamily='DejaVu Sans Mono')
    ax.text(5,.6,'D2 = P ⊕ D0 ⊕ D1 ⊕ D3 = 1001；每组最多恢复 1 个源片擦除',ha='center')
    figsave(fig,'xor')

def charts():
    # Redraw from frozen data as vectors, rather than copy a bitmap chart.
    plt.rcParams.update({'font.family':'DejaVu Sans','font.size':10,'svg.fonttype':'path','axes.grid':True,'grid.alpha':.18})
    fig,axs=plt.subplots(1,2,figsize=(10,4),layout='constrained')
    xs=np.linspace(0,.1,201);rs=[r for r in J[1]['experiment_1a'] if r['scenario']=='mtu_safe_app']
    for n in [20,37,50]:axs[0].plot(xs*100,(1-(1-xs)**n)*100,label=f'Theory N={n}')
    axs[0].scatter([r['p']*100 for r in rs],[r['measured_flr']*100 for r in rs],s=20,c='black',label='N=37 simulation')
    axs[0].set(xlabel='Independent fragment loss (%)',ylabel='Frame loss (%)');axs[0].legend(fontsize=8)
    axs[1].plot([r['p']*100 for r in rs],[r['effective_fps_20'] for r in rs],'o-',c='#1e3a8a');axs[1].set(xlabel='Independent fragment loss (%)',ylabel='Effective FPS',ylim=(0,21))
    figsave(fig,'fragility')
    trace=list(csv.DictReader((EXP/'round2_queue_trace.csv').open(encoding='utf-8-sig')))
    control=list(csv.DictReader((EXP/'round2_control_packets.csv').open(encoding='utf-8-sig')))
    # CSV column inventory is kept in audit; use scheme name and native units.
    sk='scheme'
    fig,axs=plt.subplots(1,2,figsize=(10,4),layout='constrained')
    for name,label in [('S1_burst_fifo','Burst + FIFO'),('S2_pacing_0.6_fifo','Pacing 0.60 + FIFO'),('S4_pacing_0.85_priority','Pacing 0.85 + priority'),('extra_pacing_0.92_priority','Pacing 0.92 + priority')]:
        tr=[r for r in trace if r[sk]==name]
        axs[0].plot([float(r['time_ms']) for r in tr],[float(r['workload_kB']) for r in tr],label=label,lw=1)
        values=np.sort([float(r['queue_ms']) for r in control if r[sk]==name])
        axs[1].step(values,np.arange(1,len(values)+1)/len(values),where='post',label=label,lw=1.2)
    axs[0].set(xlim=(0,200),xlabel='Virtual time (ms)',ylabel='Workload incl. residual (kB)');axs[0].legend(fontsize=7)
    axs[1].set(xlabel='Control queueing delay (ms)',ylabel='ECDF',xlim=(0,43));axs[1].legend(fontsize=7,loc='lower right')
    figsave(fig,'pacing')
    fig,axs=plt.subplots(1,2,figsize=(10,4),layout='constrained')
    base=[r for r in control if r[sk]=='S1_burst_fifo'];tr=[r for r in trace if r[sk]=='S1_burst_fifo']
    axs[0].plot([float(r['time_ms']) for r in tr],[float(r['workload_kB']) for r in tr]);axs[0].set(xlim=(0,200),xlabel='Virtual time (ms)',ylabel='FIFO workload (kB)')
    axs[1].hist([float(r['queue_ms']) for r in base],bins=25,color='#1e3a8a',edgecolor='white');axs[1].set(xlabel='Control queueing delay (ms)',ylabel='Packet count')
    figsave(fig,'fifo')
    fig,axs=plt.subplots(1,2,figsize=(10,4),layout='constrained')
    for g in [0,8,6,4]:
        rows=[r for r in J[3]['experiment_3a'] if r['G']==g];label='No FEC' if not g else f'XOR G={g}'
        axs[0].plot([r['p']*100 for r in rows],[r['theory_flr']*100 for r in rows],label=label)
        axs[0].scatter([r['p']*100 for r in rows],[r['measured_flr']*100 for r in rows],s=15)
    for st,label in [('baseline','Baseline'),('naive_static_fec','Static FEC + penalty'),('joint_adaptation','Joint adaptation')]:
        rows=[r for r in J[3]['experiment_3b'] if r['strategy']==st];axs[1].plot([r['wireless_p']*100 for r in rows],[r['effective_fps'] for r in rows],'o-',ms=3,label=label)
    axs[0].set(xlabel='Wireless loss (%)',ylabel='Frame loss (%)');axs[0].legend(fontsize=8)
    axs[1].set(xlabel='Wireless loss (%)',ylabel='Effective FPS',ylim=(0,21));axs[1].legend(fontsize=8)
    figsave(fig,'fec_adaptation')

def setup_template():
    # Retain the logo, cover typography, and both institutional declarations.
    body=doc.element.body
    for e in list(body)[46:]:body.remove(e)
    # Original template spills a trailing status/blank cover block onto page 2.
    for e in list(body)[13:24]:body.remove(e)
    if body[-1].tag!=qn('w:sectPr'):
        source=Document(TEMPLATE).sections[2]._sectPr
        body.append(copy.deepcopy(source))
    for e in body.xpath('.//w:sdt'):
        # These are the template's [状态]/date controls, not project metadata.
        e.getparent().remove(e)
    for t in doc.tables[:1]:
        for row in t.rows:
            for cell in row.cells:
                cell.text='面向户外巡检的 AR 智能眼镜\n低时延抗丢包通信系统设计与实验'
                for a in cell.paragraphs:
                    a.alignment=WD_ALIGN_PARAGRAPH.CENTER
                    for r in a.runs:font(r,18,'黑体',True)
    if len(doc.tables)>1:
        for row in doc.tables[1].rows:
            for c in row.cells[1:]:c.text=''
    for t in doc.tables[:2]:style_table(t,layout=True)
    for s in doc.sections:
        s.start_type=WD_SECTION_START.NEW_PAGE
    # Declaration ends with section break; abstract follows in same page only if
    # that section is continuous. Force a new page and retain A4 geometry.
    for sty in ['Normal','Body Text']:
        if sty not in doc.styles:continue
        s=doc.styles[sty];s.font.name='Times New Roman';s.font.size=Pt(12)
        s.paragraph_format.line_spacing=1.5;s.paragraph_format.space_after=Pt(0)
        s.element.get_or_add_rPr().append(OxmlElement('w:rFonts'))
        s.element.rPr.rFonts.set(qn('w:eastAsia'),'宋体')
        s.element.get_or_add_pPr().get_or_add_ind().set(qn('w:firstLineChars'),'0')
    for s in doc.sections:
        for hf in [s.header,s.first_page_header,s.even_page_header]:
            for a in hf.paragraphs:
                if '华中科技大学' in ''.join(a.text.split()):
                    a.clear();r=font(a.add_run('华  中  科  技  大  学  课  程  报  告'),9,'宋体',True)
                    r.font.color.rgb=RGBColor.from_string('9C2323')
    # Remove comments/old references in the rewritten body; new fields only.
    settings=doc.settings.element
    for old in settings.findall(qn('w:updateFields')):settings.remove(old)
    upd=OxmlElement('w:updateFields');upd.set(qn('w:val'),'true')
    settings.insert_element_before(upd,'w:hdrShapeDefaults','w:footnotePr','w:endnotePr','w:compat','w:docVars','w:rsids','m:mathPr','w:attachedSchema','w:themeFontLang','w:clrSchemeMapping')

def frontmatter():
    a=heading('摘  要');a.paragraph_format.page_break_before=False
    para_block('''户外巡检与应急救援需要同时传输第一视角视频、生命体征和紧急控制信息。无线丢包会经视频分片放大为整帧失效，集中发包还会使小型控制报文在共享瓶颈中排队。围绕这两个通信问题，开展 AR 智能眼镜端边云协同原型的协议审计、排队建模与抗丢包扩展验证。
以现有 Python UDP 分片重组、房间中继、本地视觉与云端交互、GTP 遥测桥接代码为基础，建立真实 JPEG 字节处理与确定性离散事件仿真相结合的实验方法。首先核对默认大报文与显式 MTU 安全分片的差异；随后比较帧内步进发包和非抢占双队列调度，推导控制包剩余服务时间界与短尾片积压递推；最后实现纯 Python 分组 XOR 前向纠错，结合真实 JPEG 质量标定，在包槽预算下联合选择源编码质量与纠错冗余。
在 50,000 B JPEG、20 fps 视频、10 Mbps 瓶颈和 1 kHz 控制压力条件下，步进与优先级联合方案将控制包排队 P99 从 40.9487 ms 降至 1.1256 ms；步进因子 0.92 将峰值工作量从 51.8400 kB 降至 1.5198 kB。独立无线丢包率 2% 时，固定 37 源片的 G=4 XOR 将帧丢失率由同批次无纠错的 51.90% 降至 3.90%；联合自适应在预算稀释模型下获得 19.70 fps。上述优化尚未合入生产主程序，结果属于模型和编解码验证，不能替代真实无线链路测量。''')
    p('关键词：AR 智能眼镜；UDP 分片；分组 XOR 纠错；包步进；优先级队列；源信道联合分配',indent=False)
    heading('Abstract')
    para_block('''Outdoor inspection and emergency response require concurrent first-person video, vital-sign telemetry and urgent control messages. Packet erasures can invalidate fragmented JPEG frames, while frame bursts delay small control messages at a shared uplink. This study audits an AR-glasses prototype and evaluates lightweight mechanisms addressing these two problems.
The existing prototype provides UDP fragmentation and reassembly, room-based relaying, local vision, cloud interactions and a GTP telemetry bridge. Frozen experiments combine real JPEG encoding and byte-level recovery with deterministic discrete-event queue simulation. Packet pacing and non-preemptive priority scheduling are evaluated separately and jointly. A block XOR code and a discrete JPEG-quality allocation rule are then validated under an explicit packet-slot budget.
For 50,000-byte JPEG frames at 20 fps over a 10 Mbps bottleneck with a 1 kHz control stress load, the proposed scheduling combination reduces control queueing P99 from 40.9487 ms to 1.1256 ms. Pacing at 0.92 reduces peak outstanding workload from 51.8400 kB to 1.5198 kB. At 2% independent wireless loss, fixed-size XOR with group size four reduces measured frame loss from 51.90% to 3.90% in the same experiment. Joint adaptation delivers 19.70 effective fps under the stipulated budget-thinning model. These extensions remain experimental and are not deployed in the production application. Real wireless evaluation is future work.''')
    p('Keywords: AR glasses; UDP fragmentation; XOR FEC; packet pacing; priority queueing; source-channel allocation',indent=False)
    toc_title=heading('目  录')
    toc_title.style=doc.styles['Normal']
    outline=OxmlElement('w:outlineLvl');outline.set(qn('w:val'),'9');toc_title._p.get_or_add_pPr().append(outline)
    a=p('',indent=False)
    field=OxmlElement('w:fldSimple');field.set(qn('w:instr'),'TOC \\o "1-3" \\h \\z \\u')
    r=OxmlElement('w:r');t=OxmlElement('w:t');t.text='目录将在 Word 中更新';r.append(t);field.append(r);a._p.append(field)
    # Dedicated body section: restart Arabic page numbering at chapter 1.
    sec=doc.add_section(WD_SECTION_START.NEW_PAGE)
    num=sec._sectPr.find(qn('w:pgNumType'))
    if num is None:num=OxmlElement('w:pgNumType');sec._sectPr.append(num)
    num.set(qn('w:fmt'),'decimal');num.set(qn('w:start'),'1')

def chapter1():
    a=heading('1 绪论');a.paragraph_format.page_break_before=False
    p('AR 智能眼镜将现场视觉、状态信息与远程协作结合起来。课程设计关注的重点是支撑这种交互的通信机制，而不是以识别算法或大模型能力替代网络分析。本章说明应用需求、相关技术及当前成果范围，为后续协议设计和实验评价确定统一口径。')
    heading('1.1 课题背景目的与意义',2)
    para_block('''在户外设备巡检、应急协作和运动辅助等场景中，佩戴者需要保持双手可用，同时向远程人员提供第一视角画面。显示端既要持续获得环境信息，也要尽快呈现心率变化、告警或控制状态。视频数据量大，小型遥测报文虽短，却可能具有更强的时效性。若二者未经区分地竞争同一上行队列，平均带宽足够也不能保证控制报文及时交付。
端边云协同原型由采集压缩、UDP 传输、HUD 显示、本地识别与云端交互组成。在功能闭环的基础上，进一步通过丢包与拥塞实验评价协议的稳定性。
研究目标分为两层。工程层面保留既有主程序，独立建立可复现实验，避免破坏演示入口；通信层面分别量化分片丢失放大、突发排队和冗余超预算的因果关系，再通过整形、调度及纠错验证改进空间。评价指标使用帧丢失率、有效帧率、排队分位数、峰值工作量和线上码率，以量化结果描述通信性能。''')
    heading('1.2 相关技术与研究现状',2)
    para_block('''IPv4 定义了分片与重组机制[1]，但应用层若将大 JPEG 作为单一 UDP 报文发送，底层分片的任意损失可能使整个数据报无法交付。RFC 8085 将报文大小控制、拥塞响应等列为 UDP 应用的重要设计问题[2]。因此，选择 UDP 并不意味着可以忽略 MTU 和带宽约束，应用仍需承担报文边界、失效处理和速率控制的责任。
实时媒体的恢复可以采用重传或前向纠错。重传以反馈及额外往返时间换取可靠性；FEC 预先加入冗余，在部分数据擦除后恢复源数据。RFC 6363 给出了面向不可靠传输上分组流的 FEC 框架[3]。课程原型采用组内单校验 XOR，原因是实现透明、依赖简单且便于穷举验证，适用于组内单擦除恢复。
发送整形与优先级调度处理不同对象。Pacing 调整分片进入共享队列的时间分布，优先级调整已有积压的服务次序。二者应采用同一业务到达样本进行消融对照，才能判断改善究竟来自降低突发强度还是优先服务控制报文。JPEG 质量调整进一步改变源流量，只有在真实字节大小和质量标定基础上才能与纠错开销联合讨论。''')
    heading('1.3 报告内容与成果边界',2)
    p('报告按方案论证、系统设计、实现和测试展开。表1-1给出原型与实验模块的对应关系，实验假设与适用边界统一在第5.8节讨论。')
    table('表1-1 项目成果与证据类型',['层次','当前内容','证据边界'],[
        ['生产原型','UDP 分片重组、房间中继、视觉与 HUD、GTP 桥接','代码存在；运行性能需实机单独测量'],
        ['Round 1','协议参数审计、独立擦除、FIFO 基线','真实报文及 JPEG；模型化链路'],
        ['Round 2','Pacer、双队列、理论递推与相位探针','离散事件仿真；无限缓冲'],
        ['Round 3','XF XOR、JPEG 标定、预算自适应','真实字节恢复；独立预算稀释'],
        ['后续工作','主程序集成、有限缓冲、实机弱网','尚未完成，不计为现有成果']],[2.1,6.2,6.36])
    heading('1.4 本章小结',2)
    p('项目的核心问题是异构业务在共享弱网中的可用性与时效性。现有原型为实验提供真实协议与图像处理入口；本阶段通过独立实验构造可检验的模型，结论范围严格限制在已执行的样本、负载与假设之内。')

def chapter2():
    heading('2 方案论证')
    p('本章先从业务约束建立通信需求，再比较传输、调度与恢复方案。选择轻量级机制的依据是课程原型的实现可控性以及可复现性，而不是预先假定某一协议始终优于其他协议。')
    heading('2.1 系统需求与评价指标',2)
    para_block('''视频强调新鲜度和连续性，过期帧继续占用网络可能使观察结果落后于现场；控制与遥测强调在视频拥塞时仍能及时得到服务；云端交互则需要可靠请求响应，并允许比本地视觉更长的处理时间。三类流量不宜以统一的帧率或统一的可靠性目标评价。
需求指标分为交付、时延和资源三个维度。交付维度采用完全重组并成功解码的帧比例；时延维度主要统计控制包在瓶颈内的纯等待时间，传播时间单独列示；资源维度计算含应用、UDP、IPv4 头的线上字节。控制流使用 64 B、1 kHz 的压力负载用于暴露共享队列问题，用于构造可重复的共享队列竞争。''')
    p('表2-1区分真实业务抽象与实验压力配置，避免把测试参数误写为产品默认参数。')
    table('表2-1 三类异构业务需求',['流量类别','主要性质','实现或实验配置'],[
        ['视频分片流','高吞吐、时效敏感、分片关联','生产默认 15 fps；实验统一 20 fps'],
        ['遥测控制流','短报文、希望优先服务','GTP 心率包 11 B；压力测试载荷 64 B'],
        ['云端交互流','突发、需可靠响应','SDK/HTTP 请求响应；不进入本轮 UDP 仿真']],[2.6,5.4,6.66])
    heading('2.2 传输与恢复方案比较',2)
    para_block('''TCP 的有序可靠字节流适合配置与交互；实时视频还需考虑重传等待与画面新鲜度。UDP 保留报文边界，由应用决定丢弃、恢复和速率。本项目采用 UDP 隔离研究分片与排队问题，并将拥塞响应作为集成要求。
应用层分片让每片有可识别的帧号和序号，为检测擦除与加入校验创造条件。与依赖内核大报文分片相比，这种可见性更适合扩展 FEC，但分片本身不会降低整帧全到的必要条件。只有在恢复能力、超时策略与码率约束一并设计后，可用性才可能提高。
组内 XOR 每组仅增加一片，编码为按位异或，解码只需同组其他源片与校验。其限制是同组两片以上擦除不可恢复。相比之下，多校验的 Reed-Solomon 具有更强恢复能力，但引入更复杂的有限域运算与实现验证成本。当前选择 XOR 是本阶段可验证的折中，后续可在同一预算下与更强编码作公平比较。''')
    heading('2.3 流量整形与队列方案比较',2)
    p('表2-2给出四种调度方案的作用对象。优先级不减少已到达的总字节工作量；步进也不自动赋予小包服务优先权，因此需要正交对照。')
    table('表2-2 四种递进调度方案',['方案','视频到达形式','瓶颈服务纪律','主要验证问题'],[
        ['S1 基线','整帧瞬时突发','共享 FIFO','帧级队头阻塞'],
        ['S2 仅步进','帧内均匀分片','共享 FIFO','削减瞬时积压'],
        ['S3 仅优先级','整帧瞬时突发','非抢占双队列','缩短控制流等待'],
        ['S4 联合','帧内均匀分片','非抢占双队列','两种收益能否同时实现']],[2.6,3.4,4.1,4.56])
    heading('2.4 开发工具与可行性分析',2)
    para_block('''项目使用 Python socket 与 OpenCV 完成网络和图像处理，JSON/CSV 保存数据，Matplotlib 绘图。XOR 采用内置整数与 bytes 运算。experiments 中的独立脚本调用生产分片器，保持演示入口稳定。
实施可行性来自两个可控制条件：同一 JPEG 基准可以固定每帧分片数，虚拟时钟可以隔离操作系统调度与真实无线随机性。在可控条件下验证机制后，按协议兼容、网络联调与实机测量的顺序推进集成。''')
    heading('2.5 本阶段方案与本章小结',2)
    p('最终采用“生产原型保持不变、实验扩展独立验证”的实施路径。发送端研究 JPEG 质量与冗余预算及帧内步进，瓶颈研究非抢占严格优先级，接收端研究 XF 校验恢复；通过数学模型、实际字节核验和统计样本互相交叉检查。')

def chapter3():
    heading('3 AR 通信系统设计')
    p('系统设计分为现有端边云原型和实验协议扩展两部分。本章先给出模块职责与真实字段，再建立可以直接与实验结果对照的传输、排队和恢复模型。')
    heading('3.1 端边云总体架构',2)
    p('图3-1展示代码层面的主要处理关系。本地检测与云端服务具有不同响应速度，视频经公网房间中继传输，遥测桥接默认在本地完成编解码并更新 HUD；共享上行竞争由独立压力场景构造。')
    svg_picture('architecture','图3-1 现有端边云原型模块关系')
    para_block('''采集端 glasses_main.py 从摄像头获取图像并进行 JPEG 编码，protocol.fragment 生成带帧号和序号的源片，发送循环逐片调用 sendto。relay_server.py 管理房间内客户端并转发 UDP。显示端 display_main.py 按帧号聚合分片，收齐后拼接、解码并绘制叠加信息，未收齐的帧最终由超时机制淘汰。
本地检测可以使用 YOLOv8n，在相应依赖和模型可用时提供检测结果；备选 Haar 路径提供较轻的能力。云端 brain_api.py 提供文本与视觉接口，其中文本入口对 429 或 1113 错误切换备用模型。文本与视觉接口分别处理请求；有上限的退避和统一错误处理列入后续集成计划。''')
    heading('3.2 视频与遥测报文设计',2)
    p('生产视频头采用网络字节序 !2sIHHHQ，字段见表3-1。GTP 心率报文为 8 B 公共头、1 B 心率载荷与 2 B CRC，共 11 B。')
    table('表3-1 视频源分片头字段',['字段','字节','语义'],[['magic',2,'固定 VR 标识'],['frame_id',4,'帧序号'],['total',2,'本帧源分片总数'],['seq',2,'本片序号，从 0 开始'],['payload_len',2,'本片有效载荷字节数'],['ts_ms',8,'发送侧时间戳，跨机测时需时钟同步']],[3.3,1.5,9.86])
    para_block('''默认 max_datagram=60000 对应每包最大应用载荷 59980 B，因此 50,000 B JPEG 只形成一个应用 UDP 数据报。若假设标准 IPv4 MTU 为 1500 B、IP 头 20 B 且允许分片，50028 B 的 IP 载荷按每片最多 1480 B 切分为 34 个内核分片[1]。该条件下的分片数用于后续模型比较。
显式 max_datagram=1400 则留下 1380 B 的 JPEG 载荷。式（3-1）给出 MTU 安全边界；实际选择比理论上限保守 72 B。在不含隧道和 IP 选项的假设下，36 片为 1428 B，末片为 368 B，合计 51776 B。20 fps 对应 8.28416 Mbps，而不是以 37 个满长包计算的 8.45376 Mbps。''')
    equation(r'L_{payload}\leq1500-20-8-20=1452\ \mathrm{B}', '3-1')
    equation(r'N=\left\lceil\frac{50000}{1380}\right\rceil=37,\quad B_{frame}=36\times1428+368=51776\ \mathrm{B}','3-2')
    heading('3.3 帧级丢失与排队模型',2)
    p('设每片独立擦除概率为 p，无纠错帧需要全部 N 片到达，成功概率为 (1−p) 的 N 次方。由此得到式（3-3）。独立擦除下的理论值作为实验对照。')
    equation(r'P_{FLR}=1-(1-p)^N,\quad F_{eff}=F(1-\widehat{P}_{FLR})','3-3')
    p('将共享瓶颈抽象为 10 Mbps 单服务器，传播固定 5 ms。工作量包含等待字节和当前在服包剩余字节，单位 kB 为 1000 B。视频每 50 ms 突发一帧；控制载荷 64 B 加 UDP/IPv4 后为 92 B，压力频率为 1 kHz。总平均利用率为 90.2016%。在忽略控制自身负载的随机相位条件下，FIFO 理论见式（3-4）。')
    equation(r'T_b=\frac{8B_{frame}}{C}=41.4208\ \mathrm{ms},\quad E[W]=\frac{T_b^2}{2T}','3-4')
    equation(r'W_q=\max\{0,T_b-(1-q)T\}','3-5')
    heading('3.4 步进与非抢占双队列设计',2)
    p('控制包进入高优队列，视频进入低优队列；链路空闲时先选高优包，但不打断当前视频片。无先行高优积压时，等待不超过单个最长视频片服务时间。若高优包自身已积压，则必须加上先行高优服务量，严格表达式如式（3-6）。')
    equation(r'W_{prio}=R_{active}+\sum S_{high,ahead},\quad S_{max}=\frac{1428\times8}{10^7}=1.1424\ \mathrm{ms}','3-6')
    p('帧内步进按第 j 片在 kT+jαT/N 的时刻入队，j 从 0 至 36。式（3-7）使用字节速率 C_B=C/8；最大积压为全部 Q_i 的最大值。第 37 片为短尾，最大值不一定出现在最后一片，因此采用逐片递推求峰值。')
    equation(r'\Delta\tau=\frac{\alpha T}{N},\quad Q_i=L_i+\max(0,Q_{i-1}-C_B\Delta\tau)','3-7')
    p('纯视频相邻满长片服务不重叠的阈值为 α≥0.845376，表示只剩单包在服占用。加入 0.736 Mbps 控制流后，平均流体速率边界约为 0.912539，用作混合流的参数扫描参考。')
    heading('3.5 XOR 纠错与联合自适应设计',2)
    p('图3-2展示实验性优化流水线。源片按组长 G 分组，各组产生一个 XOR 校验片，冗余数 K=⌈N/G⌉。最后一组按实际组长计算概率与元数据。')
    svg_picture('pipeline','图3-2 实验协议扩展与拟集成闭环')
    p('组内源片右侧补零到 1380 B 后异或。若所有源片到达，即使校验片丢失仍成功；若恰好一个源片丢失且校验到达，则可恢复。两类事件相加得到组成功概率，整帧失败概率见式（3-8）。这是分组单校验码，不具有同组多擦除恢复能力。')
    equation(r'P_{FLR,XOR}=1-\prod_{m=1}^{\lceil N/G\rceil}(1-p)^{g_m}(1+g_mp)','3-8')
    p('固定包槽预算为 37。对已标定的离散 JPEG 质量 Q 与组长 G，采用式（3-9）最大化 PSNR 与理论交付率的乘积。无 FEC 候选取 K=0；有 FEC 取 K=⌈N/G⌉。实验以 p̂=p 枚举候选工作点。')
    equation(r'\max_{Q,G}\ \mathrm{PSNR}(Q)\,[1-P_{FLR,XOR}(N(Q),G,\hat p)]','3-9')
    equation(r'\mathrm{s.t.}\quad N(Q)+K\leq37,\quad K\in\{0,\lceil N(Q)/G\rceil\}','3-10')
    p('超过预算的静态方案采用指定独立稀释惩罚，如式（3-11）。该模型在期望意义上刻画预算超额带来的附加擦除。另报告无惩罚纯无线恢复结果，以分开纠错收益和预算惩罚的影响。')
    equation(r'p_c=\max\left(0,1-\frac{37}{N+K}\right),\quad p_t=1-(1-p_w)(1-p_c)','3-11')
    heading('3.6 本章小结',2)
    p('总体设计保留真实报文开销、末片长度与业务分层。分片可见性为 XOR 扩展创造条件；步进控制到达，优先级控制服务次序，自适应控制总发送预算。三者分别通过消融实验验证其直接作用。')

def chapter4():
    heading('4 原型与实验模块实现')
    p('本章按文件职责描述已有实现，并给出本阶段独立脚本的状态机和数据记录方式。所有实验扩展保存在 experiments，不修改正式入口、生产分片器与中继服务的默认行为。')
    heading('4.1 视频采集传输与显示实现',2)
    para_block('''采集端将图像编码为 JPEG bytes，并调用 protocol.fragment 迭代产生报文。该函数按帧号、总片数和片序号附加 20 B 头，不保存重传状态。生产发送循环连续 sendto，没有片间步进等待；默认参数仍允许大报文，因此本阶段实验必须显式传入 max_datagram=1400 才是 MTU 安全场景。
显示端以帧号管理片缓存，只有片集合完整时才按序拼接并调用 imdecode；JPEG 解码成功后才形成有效显示帧。约 0.5 s 的组帧超时回收不完整帧；FEC 则负责在可恢复的擦除模式下补齐缺片。跨机时延测量采用时钟同步作为前置条件。
HUD 负责显示检测框、状态和遥测信息。图4-1采用合成背景展示检测、状态与遥测的布局。''')
    src=ROOT/'docs/stage2_results/stage2_hud_preview.png'
    if src.exists():
        Image.open(src).save(ASSET/'hud.png');svg_picture('hud','图4-1 合成背景 HUD 功能预览',9.0)
    heading('4.2 房间中继与云端容错实现',2)
    para_block('''中继在公网节点接收客户端注册与视频数据，依据房间成员关系转发。客户端约每 8 s 发送心跳，服务器以 30 s 活跃期限清理成员。该路径是应用服务器中转，不是已实现的 P2P 打洞，也没有完整 STUN、ICE 或级联 SFU。需要公网可达的中继地址和相应 UDP 端口放行。
云端交互调用与视频分片传输分离。文本接口对资源不足或限流类错误进行备用模型切换，有助于保留交互可用性；当前源码没有完整指数退避或可证明的服务时限。视觉识别失败、网络断开和授权异常仍需要用户可见的失败处理。后续增加有上限的退避、超时与监控。''')
    heading('4.3 GTP 遥测桥接实现',2)
    para_block('''v1.1_watch 目录提供遥测编解码、模拟数据源和 BLE 接口抽象。GTP 使用 !BBIH 公共头，心率和电量类型以短载荷承载数值，并用 CRC16/MODBUS 校验报文。CRC 用于发现错误，不提供身份认证、加密或抵御恶意篡改的能力。
模拟源约以 1 Hz 产生样本，心率变化达到 2 bpm 或最长静默约 5 s 时可发送，电量采用独立阈值与更长静默约束。默认桥接 channel=None 在本地完成编码、通道抽象与解码，再向 HUD 提供结果。共享上行的控制竞争由压力场景构造。BLE 实机接入按设备服务、特征值与平台权限逐项联调。''')
    heading('4.4 离散事件调度器与记录器',2)
    para_block('''Round 2 调度器维护按到达时刻排序的事件、当前服务报文与剩余时间、共享或高低两个 FIFO。到达事件先结算上一事件后的链路服务，再入队；服务完成时按照当前策略选择下一包。任何包开始服务后均不被抢占。仿真在最后控制到达之后仍将已安排的视频完整入队并排空，防止通过截断尾部流量产生虚假的低延迟。
所有方案复用同一组 2000 个控制到达时刻。指标记录到达、开始服务、完成、报文类别、线上字节、当前在服剩余服务量和先行高优数量。工作量轨迹与服务日志分别导出 CSV，允许逐包对照 Round 1 基线。相同输入的 FIFO 和优先级在持续工作条件下总工作量轨迹相同，这是检查调度器是否错误“丢掉视频”的不变量。''')
    heading('4.5 XF 校验扩展与字节级恢复实现',2)
    p('XF 校验头采用 !2sIHHHHIH，共 20 B，字段见表4-1。实验扩展使用独立 magic，不改变生产 VR 头。字段长度与打包结构逐项核对。')
    table('表4-1 XF 实验校验头字段',['字段','字节','恢复用途'],[['magic',2,'XF，与 VR 源片区分'],['frame_id',4,'避免混帧'],['N',2,'源片总数'],['group_start',2,'本组首片序号'],['group_count',2,'本组实际源片数'],['payload_len',2,'对齐片长，实验为 1380 B'],['frame_bytes',4,'原 JPEG 长度，恢复末片时截断'],['G',2,'配置组长']],[4.1,1.5,9.06])
    p('图4-2以四位字举例说明异或关系，实际运算对象为 1380 B。编码采用 int.from_bytes 转为整数、逐片按位异或，再 to_bytes 输出固定长度校验。接收端仅使用收到的 VR/XF 报文字节恢复缺片，原始 JPEG 仅在恢复后用于逐字节核验，不作为隐藏侧信息参与解码。')
    svg_picture('xor','图4-2 组内单擦除 XOR 恢复示意',11.0)
    para_block('''每一帧均重置接收器，源片乱序时按序号存放。若一组恰缺一个源片且校验存在，将校验与其余已到源片异或后得到缺片；若缺少尾片，依据 frame_bytes 去掉补零。只有全部源片齐全、拼接字节与原始 JPEG 完全一致且 imdecode 成功，才计入交付成功。重复使用静态编码包只减少不必要的源编码开销，不缓存恢复或 JPEG 解码结果。
531 项编解码边界检查覆盖源片与校验单擦除、同组双擦除失败、跨组擦除、短尾片、零字节、乱序、全校验丢失和混帧拒绝。该矩阵验证了实验编解码器与擦除恢复规则的一致性。''')
    heading('4.6 JPEG 标定与预算选择实现',2)
    para_block('''Round 3 重建 Round 1 同一张 512×384 高频纹理原图，真实调用 JPEG 编码器测量不同 Q 档的字节数，并将解码像素与原始未压缩像素比较。Q=55 的编码原为 49984 B，添加 16 B 合法 JPEG COM 段形成 50000 B 锚点，像素未改变。其余质量档不强行填充长度。
优化器枚举质量档 Q∈{30,40,50,55,60,70,80,85,90} 以及 G∈{无纠错,4,6,8}，先过滤超出 37 包预算的候选，再计算理论交付率与质量效用。离散候选集允许最优解保留未使用包槽。优化目标采用 PSNR 分贝值乘交付率的质量效用评分。''')
    heading('4.7 本章小结',2)
    p('原型提供视频、视觉、云端和遥测接口，实验模块补充模型化整形、调度和纠错能力。实现通过完整报文字节、逐包日志及可复现数据交叉验证，并为主程序集成提供接口依据。')

def chapter5():
    heading('5 性能测试与分析')
    p('本章以冻结的 Round 1 至 Round 3 数据为唯一数值来源。各图由 JSON/CSV 重绘为矢量并嵌入文档，保留原始高清 PNG 作为兼容回退。实验中的仿真时钟与真实编码器测量严格分开，不将程序运行时长解释为网络时延。')
    heading('5.1 实验配置与统计方法',2)
    p('表5-1列出公共基准。Round 1 通过三种丢失单位累计 27000 帧；Round 2 共 13 组方案、每组 2000 控制包；Round 3A 共 36000 帧，3B 共 39000 帧。各轮使用独立随机子流，不能混用不同轮次的经验值作为同一批次结果。')
    table('表5-1 公共基准与模型约束',['参数','取值与定义'],[
        ['图像基准','512×384 合成纹理；Q55 锚点 50000 B'],['显式源片','载荷 1380 B；N=37；头 20 B'],['视频','20 fps，50 ms 周期，51776 B/帧'],['共享瓶颈','10 Mbps；传播 5 ms 单独计入'],['控制压力','64 B 载荷，92 B 线上，1 kHz'],['平均负载','视频 8.28416 + 控制 0.736 = 9.02016 Mbps'],['排队模型','单服务器、非抢占、持续工作、无限缓冲'],['丢包模型','独立伯努利擦除；不含 MAC 重试与突发相关'],['随机复现','固定 seed；具体配置写入各轮 JSON'],['统计单位','工作量 kB=1000 B；时延 ms；抖动为等待时间标准差']],[3.3,11.36])
    para_block('''帧丢失率按坏帧数除以发送帧数统计，有效 FPS 定义为 20 乘成功比例，不是摄像头或播放器真实渲染帧率。每点 1000 帧的成功与失败样本使用 95% Wilson 区间评估有限样本不确定性。单点偏差不应被解读为模型被“完美证实”；重点检查差异大小、区间覆盖及模型假设。
排队时间定义为开始服务减到达；端到端的本模型部分还应加本包服务和固定传播。例如基线均值为 18.5024+0.0736+5=23.5760 ms，未计摄像头、JPEG、接收恢复和 HUD 绘制时间。抖动标准差与相邻包时延差的平均绝对值是不同指标，主表统一使用标准差。''')
    p('整理报告时补充运行 v1.1_watch 的 21 项自动化功能测试，全部通过，覆盖 GTP 回环、CRC 拒绝、模拟/BLE 回调桥接、增量节流、受损通道、结果导出和无设备 HUD 自检。BLE 相关测试使用构造回调，不属于真实设备连接；测试日志保存在 experiments/course_report/functional_tests.txt。')
    heading('5.2 Round 1 分片脆弱性基线',2)
    p('表5-2和图5-1给出显式 MTU 安全分片 N=37 的九梯度结果。在 p=2% 时理论帧丢失率为 52.65%，实测 54.50%，有效帧率 9.10 fps，说明较小的独立分片擦除会被整帧全到要求显著放大。')
    rs=[r for r in J[1]['experiment_1a'] if r['scenario']=='mtu_safe_app']
    table('表5-2 Round 1 无纠错分片擦除实验',['片丢失率','理论 FLR','实测 FLR','有效 fps'],[[f"{r['p']:.1%}",f"{r['theory_flr']:.2%}",f"{r['measured_flr']:.2%}",f"{r['effective_fps_20']:.2f}"] for r in rs])
    svg_picture('fragility','图5-1 无纠错分片的帧级脆弱性与有效帧率')
    p('默认大报文情形必须区分丢包单位。N=1 的 UDP 数据报模型与假设 IPv4 MTU 下 N=34 的内核片模型不是同一试验事件；不能以“应用只发一包”推断无线链路不存在放大，也不能把条件推导写成实际抓包结果。显式应用分片使恢复可控，但无 FEC 时仍保留全片齐备条件。')
    heading('5.3 Round 1 微突发与控制流阻塞',2)
    p('图5-2呈现周期性积压与控制流等待分布，表5-3列出基线统计。平均利用率约 90.20% 并不排除每帧 51.8 kB 的瞬时尖峰；64 B 小包若落在突发之后，仍需等待前面的视频片完成。')
    svg_picture('fifo','图5-2 共享 FIFO 的周期性微突发与控制等待分布')
    base=J[2]['schemes']['S1_burst_fifo']
    table('表5-3 FIFO 控制包基线统计',['指标','数值'],[['峰值工作量',f"{base['peak_buffer_kB']:.4f} kB"],['Mean',f"{base['mean_ms']:.4f} ms"],['P50',f"{base['p50_ms']:.4f} ms"],['P95',f"{base['p95_ms']:.4f} ms"],['P99',f"{base['p99_ms']:.4f} ms"],['Max',f"{base['max_ms']:.4f} ms"],['Jitter SD',f"{base['jitter_sd_ms']:.4f} ms"]],[7,7.66])
    p('忽略控制自身负载的理论均值为 17.1568 ms，保留 1 kHz 压力后的 18.5024 ms 并非公式失效。Round 2 另用 200000 个均匀相位低负载探针，得到与积分理论相符的均值及小于 0.0003 ms 的分位数误差，从而将负载效应与调度器错误区分开。')
    heading('5.4 Round 2 步进与优先级消融',2)
    p('图5-3对比微突发与控制等待，表5-4给出全部 13 组配置。方案名中的 α 为步进占空比。优先级与同 α 的 FIFO 总工作量相同，因此表中峰值可以相同，而控制等待显著不同。')
    svg_picture('pacing','图5-3 步进与优先级对工作量和排队时延的不同作用')
    rows=[]
    labels={'S1_burst_fifo':'S1 突发 FIFO','S3_burst_priority':'S3 突发优先级','S4_pacing_0.85_priority':'S4 0.85 优先级'}
    for name,s in J[2]['schemes'].items():
        label=labels.get(name,('S2 '+name.split('_')[2]+' FIFO') if name.startswith('S2') else '扩展 '+name.split('_')[2]+' 优先级')
        rows.append([label]+[f"{s[k]:.3f}" for k in ['peak_buffer_kB','mean_ms','p50_ms','p95_ms','p99_ms','max_ms','jitter_sd_ms']])
    table('表5-4 全部调度方案统计',['方案','峰值 kB','Mean','P50','P95','P99','Max','SD'],rows,[3.7,1.7,1.55,1.55,1.55,1.55,1.55,1.51])
    p('表5-4时延列单位均为 ms。S4 α=0.85 相比 S1 将 P99 从 40.9487 ms 降至 1.1256 ms，降幅 97.25%；峰值降为 4.9266 kB，降幅 90.50%。α=0.92 扩展方案将峰值进一步降至 1.5198 kB，降幅 97.07%。不能把 α=0.85 的视频单流 1.428 kB 结果套用于保留控制负载的 4.9266 kB 场景。')
    p('表5-5核对短尾片递推与含控制流的差异。快捷末包表达式在低 α 下低估峰值，因为倒数第二个满长片之后的积压可能更高。纯视频阈值 0.8454 与控制流体平均阈值 0.9125 解释了边界右移，但后者仍需离散到达验证。')
    al=[]
    for name,s in J[2]['schemes'].items():
        if name.startswith('S2'):
            al.append([s['alpha'],f"{s['delta_ms']:.6f}",f"{s['supplied_shortcut_peak_kB']:.4f}",f"{s['video_only_exact_peak_kB']:.4f}",f"{s['peak_buffer_kB']:.4f}"])
    table('表5-5 步进积压的短尾片修正',['α','片间隔 ms','末包快捷 kB','精确视频 kB','含控制 kB'],al,[1.3,3.0,3.5,3.5,3.36])
    para_block('''S1 与 S3 的峰值都约为 51.84 kB，说明优先级重新分配服务顺序，并不使视频积压消失。相同 α 下总工作量一致是持续工作不变量；若实现改变了峰值而没有改变输入，必须检查是否误丢视频或让链路异常空闲。S3 与 S4 的控制等待在本次样本中几乎重合，恰好体现优先级已将帧级排队变成单片剩余服务。
增大 α 会推迟视频末片完成，因此“缓冲更低”并非免费收益。α=0.95 优先级方案最大帧完成约 46.5705 ms，在本轮 50 ms 周期内仍排完，但链路波动后未必保留相同裕量。无限缓冲模型没有真实 Tail-Drop，不能据此宣称彻底消除浅缓冲丢包。''')
    heading('5.5 Round 3A XOR 理论与恢复验证',2)
    p('表5-6给出理论 FLR 与字节恢复实测 FLR 的逐梯度对照，单元为“理论/实测”，单位 %。本轮无纠错 p=2% 为 51.90%，与 Round 1 的 54.50% 属于不同随机样本，二者都不应被替换或混合。')
    rows=[]
    for prob in sorted({r['p'] for r in J[3]['experiment_3a']}):
        vals=[]
        for g in [0,8,6,4]:
            r=next(r for r in J[3]['experiment_3a'] if r['p']==prob and r['G']==g)
            vals.append(f"{r['theory_flr']*100:.2f}/{r['measured_flr']*100:.2f}")
        rows.append([f'{prob:.1%}']+vals)
    table('表5-6 固定 N 等于 37 的 XOR 帧丢失率',['无线 p','无 FEC','G8 K5','G6 K7','G4 K10'],rows,[2.0,3.16,3.16,3.16,3.18])
    para_block('''在 2% 独立擦除时，G=4 的实测帧丢失率为 3.90%，有效帧率为 19.22 fps；G=6 为 5.00%，G=8 为 5.50%。较短分组增加校验数量，减小同组发生多擦除的机会，但占用更多带宽。理论模型保留末组实际片数，对 G=4、N=37 的最后单源组不套用满组概率。
36 个理论点有 35 个落在逐点 95% Wilson 区间内。该统计不保证所有点都落入，也不是多重比较校正后的整体置信声明。与理论的偏差来源包括每点仅 1000 帧及随机抽样；模型适用范围仍是独立擦除，不覆盖连续深衰落、接收超时、恶意篡改或任意位翻转。''')
    heading('5.6 JPEG 源码率失真标定',2)
    p('表5-7列出真实编码测量值。PSNR 相对同一张原始合成像素计算，Q55 的 16 B COM 锚点不改变像素。噪声纹理导致整体 PSNR 较低，不能把这张图的档位差异解释为自然场景中的普遍主观画质差异。')
    table('表5-7 同一原图的 JPEG 质量标定',['Q','JPEG B','N','线上 B/帧','Mbps','PSNR dB'],[[r['quality'],r['jpeg_bytes'],r['N'],r['source_wire_bytes'],f"{r['source_wire_mbps']:.5f}",f"{r['psnr_db']:.5f}"] for r in J[3]['source_calibration']],[1.1,2.7,1.1,3.4,3.0,3.36])
    p('固定 Q55 叠加 G4 校验后为 37+10=47 包，比 37 包预算超出 27.03%。线上字节为 51776+10×1428=66056 B/帧，即视频 10.56896 Mbps，加控制流后为 11.30496 Mbps，超过 10 Mbps 物理链路。包数超额、相对满包槽的字节超额和相对原始短尾基线的字节超额是三种不同口径，不能混写。')
    heading('5.7 Round 3B 预算下的联合自适应',2)
    p('图5-4左图给出 XOR 理论与实测，右图比较预算模型下的三策略；表5-8量化典型工作点。静态 FEC 的低帧率由指定独立稀释拥塞模型产生，不是实际有限路由队列压测。')
    svg_picture('fec_adaptation','图5-4 XOR 恢复验证与预算受限自适应有效帧率')
    rows=[]
    stnames={'baseline':'固定无纠错','naive_static_fec':'固定 FEC','joint_adaptation':'联合自适应'}
    for prob in [0,.02,.05,.1]:
        for r in J[3]['experiment_3b']:
            if r['wireless_p']==prob:
                rows.append([f'{prob:.0%}',stnames[r['strategy']],f"{r['N']}+{r['K']}",f"{r['offered_wire_mbps']:.4f}",f"{r['effective_fps']:.2f}",f"{r['measured_reward_db_times_delivery']:.4f}"])
    table('表5-8 三策略预算惩罚下的典型结果',['无线 p','策略','N+K','Mbps','有效 fps','质量效用'],rows,[1.5,3.4,1.8,2.5,2.5,2.96])
    p('在 p=2% 时，联合方案选择 Q30、G4、N21、K6，共 27 包，线上视频 5.9968 Mbps，实测 19.70 fps。固定无纠错为 9.38 fps，超预算固定 FEC 为 0.70 fps。若去掉预算惩罚，后者理论上可达 19.311 fps，因此不能将其失败归因于 XOR 自身无效。相对于 Q55，Q30 在该合成图上的 PSNR 降低约 0.2116 dB；自然图像和主观感受仍需多样本验证。')
    p('表5-9列出最优档位轨迹。中低丢包选择 Q40、27 源片和 7 校验片；较高丢包选择 Q30、21 源片和 6 校验片。冗余比例增加不等于绝对校验片数持续增加，留下未用包槽来自离散候选与指定效用目标。')
    trajectory=[r for r in J[3]['experiment_3b'] if r['strategy']=='joint_adaptation']
    table('表5-9 联合自适应工作点轨迹',['无线 p','Q','G','N','K','总包数','有效 fps'],[[f"{r['wireless_p']:.1%}",r['quality'],r['G'] or '无',r['N'],r['K'],r['total_packets'],f"{r['effective_fps']:.2f}"] for r in trajectory],[2.0,1.3,1.3,1.3,1.3,3.0,4.46])
    heading('5.8 有效性威胁与本章小结',2)
    para_block('''证据与实现范围：本报告的实测指 Python 程序实际执行的离散事件仿真、真实 JPEG 编解码与字节级恢复测量。Pacer、双队列、XF 和联合分配仍为实验扩展；真实 BLE 设备、生产兼容、恶意报文处理与户外端到端性能属于后续联调内容。生产文本接口提供备用模型切换，指数退避和视觉接口的统一容错列入集成计划。
业务与测量假设：64 B、1 kHz 为控制压力负载，模拟遥测源约为 1 Hz。跨机时间戳需同步时钟；默认本地遥测桥接与共享无线出口压力场景分别评价。IPv4 的 34 片结论以 MTU 1500 B、无选项且允许分片为条件，实际 DF、路径 MTU 与隧道开销需单独确认。
模型适用范围：FIFO 公式使用独立随机相位与低控制自负载假设；非抢占单片上界要求前方没有高优积压，混合流阈值 0.9125 为平均速率近似。XOR 每组仅能恢复一个擦除。预算稀释在期望上刻画附加丢失，不等同于有限缓冲 Tail-Drop，亦不保证每帧恰交付 37 包。
内部有效性方面，理论与仿真共用部分字节参数，若共同参数错误也可能获得一致曲线。因此增加了头结构长度检查、独立手算、基线逐包比对、工作量不变量、20 万相位积分和 531 项编解码检查，而不只比较一条曲线。恢复接收器不得读取原始缺失片，避免因实验侧信息泄漏产生虚假成功。
外部有效性方面，当前只使用一张合成原图、固定平均链路容量、独立擦除、理想丢包估计和无限缓冲。未测自然视频、突发相关丢包、编码 CPU、FEC 恢复等待、重排序超时、Wi-Fi 重试、蜂窝调度与真实 BLE。质量评分是指定效用而非标准视频 PSNR，不能据此声称完成全场景视觉质量优化。
三轮结果分别证明模型内的失效机制和改进空间：片级擦除显著放大为帧失效；优先级削减控制流等待而步进削减突发工作量；纠错必须与源流量共享预算。结果支持进入真实网络集成测试，但不足以直接宣称产品在户外环境已经达到这些指标。''')

def chapter6():
    heading('6 总结与展望')
    heading('6.1 工作总结',2)
    para_block('''（1）完成现有原型审计，明确 UDP 视频头为 20 B、GTP 心率整包为 11 B，识别默认大数据报与显式 MTU 安全分片的不同风险。梳理端边云视觉、房间中继和遥测桥接的实际边界，纠正未实现指数退避、默认心率共网上行和 P2P 打洞等不准确表述。
（2）完成共享队列基线及 13 组调度对照。在固定压力模型中，Pacing 与非抢占优先级分别控制入队突发和服务次序；控制 P99 可由 40.9487 ms 降至 1.1256 ms，α=0.92 可将峰值工作量降至 1.5198 kB。精确递推与低负载探针解释了短尾片、控制流负载和阈值右移。
（3）实现纯 Python 分组 XOR 实验协议与真实 JPEG 标定。在独立 2% 擦除下，G4 将固定 N37 的坏帧率降至 3.90%；预算模型中联合选择质量和冗余取得 19.70 fps。数据说明冗余应从总预算内分配，不能无条件叠加于既有高码率流。
（4）保留可复现实验脚本、JSON、CSV、逐包日志与图表，生产主程序保持原样。本阶段成果是已验证的实验协议与模型，并非已部署的 v2.0 产品。''')
    heading('6.2 集成与真实网络实验计划',2)
    para_block('''第一步将协议参数显式配置化，为 max_datagram=1400 提供兼容开关，增加版本与能力协商，确保旧 VR 接收器不会误解析 XF。源片与校验片需统一帧标识、超时、缓存上限和报文合法性检查。正式接入前，先以回环和局域网验证新旧模式兼容。
第二步实现发送侧单调时钟 Pacer，并在可以控制的中继出口部署高低队列。应用层队列只能安排进入内核前的顺序，不能自动重排已经塞入路由器 FIFO 的报文；若瓶颈位于外部无线网络，还需操作系统队列或可管理网关配合。应记录视频完成时间、防止高优流失控导致低优饥饿，并为告警做鉴权与限速。
第三步在 Linux tc netem 与有限队列条件下模拟随机丢包、突发丢包、带宽变化和 Tail-Drop，采集抓包、队列长度与接收日志。然后在实机 Wi-Fi/4G 和 BLE 上重复关键工作点，使用同步时钟或单机往返方法测量真实端到端延迟。对照实验保持图像、负载、预算与随机种子一致，分别统计编码、排队、传播、恢复及渲染耗时。
第四步加入多自然图像、多运动视频与丢包估计误差测试。质量档可以加密，评价补充整体 MSE、结构相似性与主观可读性；纠错可加入交织或多校验方案，在相同线上预算下比较。反馈应处理估计窗口、迟滞与测量滞后，避免质量和冗余快速振荡。''')
    heading('6.3 公网中继规模化分析',2)
    p('NAT 映射保活依赖真实设备行为[4]。设希望容忍连续 m 次心跳丢失，调度和抖动裕量为 J，则可使用式（6-1）作为条件边界。当前 8 s 心跳、30 s 服务端活跃期不意味着任何 NAT 都保证维持；必须测量最短映射保持时间。')
    equation(r'(m+1)T_{hb}+J<\min(T_{NAT,min},30\ \mathrm{s})','6-1')
    p('若单中继复制一条 R₀ 视频给 M 个观看端，出口需求约为 M×R₀。1 Gbps 在不计其他开销时对 8.28416 Mbps 视频约支持 120 个副本，按 80% 预算约 96 个，均为理想容量估算而非压测并发数。K 叉树深 H 的叶子数为 K 的 H 次方，但每个中间节点仍需 K×R₀ 出口，跨层传播、故障与资源成本不会消失。仓库尚无级联实现，不能将树模型称为已支持万级并发。')
    equation(r'B_{relay}=M R_0,\quad M_{tree}=K^H','6-2')

def backmatter():
    heading('参考文献')
    refs=[
        '[1] POSTEL J. Internet Protocol: RFC 791[S/OL]. 1981. https://www.rfc-editor.org/rfc/rfc791.',
        '[2] EGGERT L, FAIRHURST G, SHEPHERD G. UDP Usage Guidelines: RFC 8085[S/OL]. 2017. https://www.rfc-editor.org/rfc/rfc8085.',
        '[3] WATSON M, BEGEN A, ROCA V. Forward Error Correction (FEC) Framework: RFC 6363[S/OL]. 2011. https://www.rfc-editor.org/rfc/rfc6363.',
        '[4] AUDET F, JENNINGS C. Network Address Translation (NAT) Behavioral Requirements for Unicast UDP: RFC 4787[S/OL]. 2007. https://www.rfc-editor.org/rfc/rfc4787.',
        '[5] huster-chen23. aiglass 源代码仓库[CP/OL]. https://github.com/huster-chen23/aiglass. 本地审计文件 protocol.py、relay_server.py、glasses_main.py、display_main.py、brain_api.py 与 versions/v1.1_watch.',
        '[6] AIGlass 项目实验记录. Round 1 基线实验数据[DS]. experiments/round1_summary.json 与 round1_baseline_eval.py.',
        '[7] AIGlass 项目实验记录. Round 2 步进与优先级实验数据[DS]. experiments/round2_summary.json 与 round2_pacing_priority_eval.py.',
        '[8] AIGlass 项目实验记录. Round 3 XOR 与联合自适应实验数据[DS]. experiments/round3_summary.json 与 round3_fec_adaptation_eval.py.'
    ]
    for text in refs:
        a=p(text,indent=False);a.paragraph_format.line_spacing=1.25;a.paragraph_format.space_after=Pt(8)
        for r in a.runs:font(r,10.5)
    p('网络规范用于说明协议机制，项目数值均来自本地代码与冻结实验数据[5–8]。访问与整理日期为 2026 年 11 月 12 日。')
    heading('附录 A 实验复现与产物索引')
    p('实验应在仓库根目录执行，先安装项目要求的 Python 依赖。三个命令会覆盖同名实验结果，复核前应保留现有 JSON/CSV 与源文件校验值。实验无需修改正式主程序。')
    for cmd in ['python experiments/round1_baseline_eval.py','python experiments/round2_pacing_priority_eval.py','python experiments/round3_fec_adaptation_eval.py']:
        a=p(cmd,indent=False)
        for r in a.runs:font(r,10.5)
    table('表A-1 可复核产物',['轮次','关键文件与用途'],[
        ['Round 1','round1_summary.json；round1_results.md；分片擦除与 FIFO CSV；fig1、fig2'],
        ['Round 2','round2_scheme_metrics.csv；round2_control_packets.csv；queue_trace、queue_events、service_log；fig3'],
        ['Round 3','round3_source_calibration.csv；candidates.csv；3a/3b summary 与 per_frame；原图与 JPEG 样本；fig4'],
        ['报告','build_course_report.py；course_report/assets 中矢量图与兼容 PNG；文档校验记录']],[2.4,12.26])
    p('表A-2列出本次报告所用结果文件的 SHA-256 摘要前 16 位，用于快速检查数据版本。完整摘要与模板摘要保存在报告生成目录的 validation.json。该摘要描述文件内容，不把工作区未提交实验误标为远程仓库已发布版本。')
    table('表A-2 报告数据来源校验',['文件','SHA-256 前 16 位'],[[f'round{i}_summary.json',hashlib.sha256((EXP/f'round{i}_summary.json').read_bytes()).hexdigest()[:16]] for i in [1,2,3]],[8.0,6.66])
    heading('附录 B 验证矩阵与答辩口径')
    p('表B-1归纳已经执行的校验与尚未覆盖的风险。实验脚本的“通过”只对应该脚本实际断言的条件，不应扩大为系统端到端验收通过。')
    table('表B-1 验证矩阵',['项目','已执行','尚未覆盖'],[
        ['原型功能','21 项自动化测试通过','BLE 实机、摄像头、公网连续运行'],
        ['协议','真实头部与分片长度检查','隧道 MTU、IPv6、恶意长度'],
        ['调度','手算、逐包对齐、非抢占、不变量','真实内核 qdisc、有限缓冲丢弃'],
        ['理论收敛','200000 低负载相位探针','链路容量随时间变化'],
        ['XOR','531 项编码与擦除边界检查','比特翻转、认证、接收超时'],
        ['JPEG','9 档实际编码与相对 PSNR','多自然图像、主观质量、CPU 时延'],
        ['自适应','候选枚举、预算过滤、理想估计','反馈误差、振荡、实网闭环']],[2.5,6.1,6.06])
    questions=[
        ('为什么选择 UDP 而不用 TCP','视频研究重点是帧新鲜度和应用可控恢复，UDP 便于隔离分片、纠错与调度机制；TCP 适合可靠字节交付，云端交互仍走可靠请求响应。选择不是普遍优劣结论，后续可加入同预算的传输协议比较。'),
        ('默认 60000 B 一定会形成 34 个 IP 分片吗','不是。34 来自 50000 B JPEG、20 B 应用头、8 B UDP、标准 IPv4 MTU1500 且允许分片的条件推导。不同 DF、PMTU 或隧道可能导致其他行为，需抓包验证。'),
        ('为什么 α=0.85 不是小于 2 kB','纯视频阈值约 0.8454，仅视频可到约 1.428 kB。在 0.736 Mbps 控制压力下平均边界右移，α=0.85 为 4.9266 kB；α=0.92 实测为 1.5198 kB。'),
        ('优先级是否保证所有控制包等待都小于 1.1424 ms','仅在没有先行高优积压时成立。一般等待为当前在服剩余时间加先行高优服务量，若高优流超载也会积压，因此必须配套准入和限速。'),
        ('静态 FEC 为什么反而只有 0.70 fps','47 包超出 37 包预算，指定独立稀释模型施加额外擦除，p=2% 时总擦除约 22.85%。无预算惩罚时其理论为 19.311 fps，不能据此认定 FEC 本身无效或把模型当成实网 Tail-Drop。'),
        ('这些提升是否已经在眼镜上实现','没有。生产原型和实验扩展分开；Pacer、双队列、XF 和自适应已在实验代码中验证，正式接入、有限缓冲与真实 Wi-Fi/4G/BLE 测试是下一步任务。')]
    for title,ans in questions:
        a=p(title,indent=False);a.paragraph_format.keep_with_next=True;font(a.runs[0],12,'黑体',True);p(ans)
    heading('致谢')
    p('感谢课程教学提供网络协议分析、排队建模和实验验证的学习机会，感谢开源项目及相关工具的贡献者。已有代码与外部规范均在报告中标注来源，实验数据和结论保留复核入口。报告中的限制和后续计划将作为下一阶段课程实验的实施依据。')

def audit():
    sources={str(TEMPLATE):hashlib.sha256(TEMPLATE.read_bytes()).hexdigest()}
    for i in [1,2,3]:
        f=EXP/f'round{i}_summary.json';sources[str(f)]=hashlib.sha256(f.read_bytes()).hexdigest()
    z=zipfile.ZipFile(FINAL);xml=z.read('word/document.xml').decode('utf-8')
    assert all(s not in xml for s in ['小岳岳','郭德纲','U202415102','XXX系统','错误!未找到引用源'])
    assert xml.count('<m:oMath')>=10
    a={'output':str(FINAL),'template':str(TEMPLATE),'source_sha256':sources,'native_math_nodes':xml.count('<m:oMath'),'vector_images':len([x for x in z.namelist() if x.endswith('.svg')]),'cover_metadata':'intentionally blank by user request','portrait_images':False,'body_characters':len(''.join(log)),'figures':'all charts and diagrams SVG with PNG fallback; HUD is a synthetic raster UI screenshot'}
    (OUT/'validation.json').write_text(json.dumps(a,ensure_ascii=False,indent=2),'utf-8')
    (OUT/'report_content.txt').write_text('\n'.join(log),'utf-8')
    print(json.dumps(a,ensure_ascii=False,indent=2))

def main():
    contract=f'''# Course report template contract
Reference: {TEMPLATE}
SHA256: {hashlib.sha256(TEMPLATE.read_bytes()).hexdigest()}
Reference render: course_report/template.pdf (44 pages; examples and instructions included).
Source template A4 21 × 29.7 cm. Main margins top 3.25, bottom 2.70, left/right 3.17 cm; cover top/bottom 2.54 cm.
Retain logo and cover, declaration and authorization wording. Clear all personal metadata and signatures per user. Remove sample NFV/OBS chapters and tutorial chapter.
Body 宋体 / Times New Roman 12 pt, first indent 24 pt, line spacing 1.5. Headings 黑体 18/14/12 pt. Chapter starts on new page. Captions 黑体 12 pt.
Three-line tables, repeating headers, no vertical lines. Native OMML math. SVG charts/diagrams with PNG compatibility fallback. Safe synthetic HUD only.
Front: cover, declarations, Chinese abstract, English abstract, TOC. Body: introduction, alternatives, design, implementation, experiments, conclusions. Back: references, reproducibility, checks, acknowledgments.
Editable parts: document body, styles for source roles, numbering controls and fields. Existing header/footer design retained; page numbers reset to Arabic for body. Deliberate section simplification removes accidental blank status page and obsolete continuous/odd breaks.
Preserve source file byte-for-byte. Updated fields, pagination, image geometry, figures and table continuity must be verified in Word/PDF before delivery.
'''
    (OUT/'artifact.md').write_text(contract,'utf-8')
    diagrams();charts();setup_template();configure_numbering(doc);frontmatter()
    chapter1();chapter2();chapter3();chapter4();chapter5();chapter6();backmatter()
    # Clean up revisions/placeholders inherited from the illustrative template.
    for e in doc.element.body.xpath('.//w:bookmarkStart|.//w:bookmarkEnd'):
        e.getparent().remove(e)
    for e in doc.element.body.xpath('.//w:commentRangeStart|.//w:commentRangeEnd|.//w:commentReference'):
        e.getparent().remove(e)
    for s in doc.sections:
        # The unchanged cover geometry remains distinct from the main text.
        s._sectPr.find(qn('w:type')).set(qn('w:val'),'nextPage') if s._sectPr.find(qn('w:type')) is not None else None
    doc.core_properties.title='面向户外巡检的 AR 智能眼镜低时延抗丢包通信系统设计与实验'
    doc.core_properties.subject='计算机通信与网络课程报告'
    doc.core_properties.author='';doc.core_properties.last_modified_by=''
    doc.save(FINAL);audit()

if __name__=='__main__':main()
