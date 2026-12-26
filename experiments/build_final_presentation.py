"""Build the final 24-slide / 25-minute course presentation with python-pptx.

All numeric experiment tables are loaded from Round 1–3 JSON, never retyped.
PowerPoint notes contain the spoken script; Markdown adds five Q&As per page.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import struct

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT/"experiments"
PPT_NAME = "AIGlass_AR通信架构设计与实验汇报_最终版.pptx"
MD_NAME = "汇报讲稿_最终25分钟版.md"
FONT = "Microsoft YaHei"
C = {"navy":"102E43", "blue":"2D668D", "teal":"087F78", "orange":"BC6829",
     "ink":"173347", "muted":"526B7B", "bg":"F3F7F9", "white":"FFFFFF",
     "line":"D8E3E9", "pale":"E4F2F0", "red":"B74739"}
W, H = 13.333333, 7.5
SLIDES = []
QA = {}


def rgb(value):
    return RGBColor.from_string(C.get(value, value))


def text(slide, content, x, y, w, h, size=20, color="ink", bold=False, align=PP_ALIGN.LEFT):
    shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = shape.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(.015)
    tf.margin_top = tf.margin_bottom = Inches(.015)
    for i, line in enumerate(str(content).split("\n")):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = line
        p.font.name, p.font.size, p.font.bold = FONT, Pt(size), bold
        p.font.color.rgb = rgb(color)
        p.alignment = align
        p.line_spacing = 1.12
        p.space_after = Pt(5)
    return shape


def box(slide, x, y, w, h, fill="white", line=None, rounded=True):
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE,
                                   Inches(x), Inches(y), Inches(w), Inches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb = rgb(fill)
    if line:
        shape.line.color.rgb = rgb(line)
    else:
        shape.line.fill.background()
    if rounded:
        shape.adjustments[0] = .08
    return shape


def card(slide, title, body, x, y, w, h, tint="white", accent="teal", body_size=19):
    box(slide, x, y, w, h, tint, "line")
    text(slide, title, x+.22, y+.18, w-.44, .6, 22, accent, True)
    text(slide, body, x+.22, y+.95, w-.44, h-1.1, body_size)


def equation(slide, formula, explanation, y=2.0, h=1.22, size=27):
    box(slide, .65, y, 12.03, h, "navy")
    text(slide, formula, .9, y+.18, 11.53, h-.3, size, "white", True, PP_ALIGN.CENTER)
    if explanation:
        text(slide, explanation, .75, y+h+.19, 11.85, .8, 17, "muted")


def picture(slide, path, x, y, w, h):
    with Image.open(path) as im:
        ratio = im.width/im.height
    dw, dh = min(w, h*ratio), min(h, w/ratio)
    return slide.shapes.add_picture(str(path), Inches(x+(w-dw)/2), Inches(y+(h-dh)/2),
                                    width=Inches(dw), height=Inches(dh))


def table(slide, headers, rows, x=.65, y=1.7, w=12.03, h=4.6, widths=None, size=16):
    shape = slide.shapes.add_table(len(rows)+1, len(headers), Inches(x), Inches(y),
                                   Inches(w), Inches(h))
    tb = shape.table
    if widths:
        for col, weight in zip(tb.columns, widths):
            col.width = Inches(w*weight/sum(widths))
    for ri, row in enumerate([headers]+rows):
        for ci, value in enumerate(row):
            cell = tb.cell(ri, ci)
            cell.margin_left = Inches(.08)
            cell.margin_right = Inches(.04)
            cell.margin_top = cell.margin_bottom = Inches(.018)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            cell.fill.fore_color.rgb = rgb("navy" if ri == 0 else ("white" if ri % 2 else "pale"))
            cell.text = str(value)
            for p in cell.text_frame.paragraphs:
                p.font.name, p.font.size = FONT, Pt(size)
                p.font.bold = ri == 0
                p.font.color.rgb = rgb("white" if ri == 0 else "ink")
                p.space_after = Pt(0)
                p.alignment = PP_ALIGN.LEFT if ci == 0 else PP_ALIGN.CENTER
    return shape


def flow(slide, nodes, x=.7, y=2.0, w=11.9, h=1.1):
    gap = .38
    width = (w-gap*(len(nodes)-1))/len(nodes)
    for i, (head, detail) in enumerate(nodes):
        xx = x+i*(width+gap)
        box(slide, xx, y, width, h, "navy")
        text(slide, head, xx+.08, y+.13, width-.16, .43, 19, "white", True, PP_ALIGN.CENTER)
        text(slide, detail, xx+.08, y+.63, width-.16, .32, 12, "white", False, PP_ALIGN.CENTER)
        if i < len(nodes)-1:
            text(slide, "→", xx+width+.025, y+.29, .32, .45, 24, "orange", True)


def page(prs, section, title, subtitle, seconds, speech, questions, evidence="仿真验证"):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = rgb("bg")
    n = len(SLIDES)+1
    text(slide, f"AIGLASS  /  {section}", .65, .22, 8.6, .25, 10, "muted", True)
    text(slide, evidence, 10.2, .2, 2.45, .3, 11, "teal", True, PP_ALIGN.RIGHT)
    text(slide, title, .65, .72, 12.03, .65, 30, "navy", True)
    text(slide, subtitle, .67, 1.38, 11.95, .38, 13, "muted")
    text(slide, f"《计算机网络与通信》课程设计  ·  {section}", .67, 7.13, 9.3, .22, 9, "muted")
    text(slide, f"{n:02d} / 24", 11.6, 7.08, 1.03, .3, 11, "muted", False, PP_ALIGN.RIGHT)
    assert len(questions) == 5
    SLIDES.append({"page": n, "section": section, "title": title, "seconds": seconds,
                   "speech": speech, "questions": questions, "evidence": evidence})
    return slide


def caption(slide, content):
    text(slide, content, .72, 6.85, 11.95, .22, 9.5, "muted")


def figure_page(slide, filename, takeaway):
    picture(slide, EXP/filename, .57, 1.90, 12.18, 4.40)
    text(slide, takeaway, .7, 6.40, 11.95, .38, 15, "teal", True)


def qa(key, question, answer):
    QA[key] = (question, answer)


def make_qa():
    qa("tcp", "为什么不直接使用TCP？", "TCP提供可靠有序字节流，适合问答等可靠事务；实时画面更看重新鲜度，重传旧字节可能拖延新内容交付。因此本原型选择UDP并研究帧级补偿，不主张TCP永远更慢。也未声称自研方案优于已成熟的WebRTC。")
    qa("60000", "默认60000 B究竟错在哪里？", "50000 B并未超过UDP的常见IPv4最大载荷65507 B；问题是远超常见路径MTU。假设IPv4 MTU=1500、无选项且允许分片时，一个应用UDP报文需要34个IP分片。若DF/PMTU策略禁止分片，也可能发送失败。本轮没有实测路径MTU。")
    qa("orthogonal", "Pacing和Priority分别解决什么？", "Pacing改变入队时间，削减微突发；非抢占Priority改变出队顺序，让控制包只等当前在服包和先行高优包。相同输入下，持续工作的链路总工作量不因调度顺序而变，因此Priority单独不能削减总积压。")
    qa("xor_rs", "XOR-FEC与Reed–Solomon有什么区别？", "单组一片XOR校验通常只能修复一片擦除；RS在参数与有限域实现正确时可用多个校验片恢复多片擦除。XOR实现轻量、易验证，但冗余利用率与抗突发能力有限；本轮未做RS性能对照。")
    qa("naive", "为什么静态加FEC反而只有0.70 fps？", "在指定预算稀释模型中，37源片加10校验片超出37包预算，pc=1-37/47=21.28%。叠加2%无线擦除后总擦除约22.85%，导致同组多擦除。去掉预算惩罚时，其理论有效帧率仍有19.31 fps，不能归咎于FEC本身。")
    qa("evidence", "这些是实网或真实眼镜测试吗？", "第一阶段有可运行的软件原型和历史HUD截图；Round 1–3是生产分片/JPEG编解码器参与的随机擦除仿真、确定性离散事件仿真和字节级协议扩展验证。没有声称实测Wi-Fi/4G、真实眼镜射频或真实内核队列。")
    qa("scenario", "为什么选择高危救援场景，是否经过现场部署？", "场景用于说明画面与紧急控制时效性的不同需求，并非已经落地救援系统。当前为课程软件原型；不能承担实际生命安全保障，也未经过现场可靠性验收。")
    qa("fps", "当前系统默认就是20 fps吗？", "不是。config.py默认15 fps、JPEG质量55、采集缩放0.5。实验显式统一20 fps，便于50 ms帧周期建模；本地HUD截图帧率也不能当成远程端到端视频帧率。")
    qa("hr", "64 B、1 kHz真的是心率上报频率吗？", "不是。它是高频控制/告警压力流，含UDP/IPv4后92 B，占0.736 Mbps。原GTP心率包是11 B，模拟源1 Hz采样并按2 bpm变化/5秒静默节流；BLE由设备通知驱动，默认桥接在本地。")
    qa("glm", "GLM 429是否已经实现指数退避？", "没有。brain_api.chat_complete在异常字符串含429或1113时，尝试文本备用模型；ask_vision没有相同回退，也无指数退避。限次退避、抖动、超时与熔断属于后续集成计划。")
    qa("local", "YOLO与GLM是同一条同步流水线吗？", "本地检测线程与按需云端问答承担不同任务。YOLO可选，失败尝试Haar；降级仍受本机OpenCV能力影响。云问答不承诺实时推理SLA，截图只是功能证据。")
    qa("relay", "这是P2P打洞吗？", "不是。两端向公网UDP服务器注册并周期保活，由服务器按房间转发。它利用客户端主动出站建立映射，未实现STUN/ICE直连打洞或标准TURN协议。")
    qa("11b", "11 B心率包与20 B图传头是否矛盾？", "是两个不同协议。视频头为20 B的!2sIHHHQ；GTP遥测头8 B，心率载荷1 B，CRC-16/MODBUS为2 B，总计11 B。不能把遥测CRC说成视频头中已有的FEC或认证机制。")
    qa("delay", "排队时延是不是完整端到端时延？", "不是。实验排队时延仅从入队到开始服务，不含当前包序列化、单独5 ms传播，也未包含采集、编码、CPU调度和显示。跨机时间戳测量还需要时钟同步，不能用同机历史毫秒数外推公网。")
    qa("assumption", "独立丢包假设是否适合真实无线？", "这是可解释的第一步模型，真实无线常有突发相关性、重试和时变容量。因此理论只在明确的独立擦除条件下对标，下一步应增加Gilbert–Elliott及实网抓包。")
    qa("jpeg", "缺一片JPEG是否一定无法解码？", "某些JPEG解码器可能容忍部分损坏，但当前display_main必须收齐所有分片才调用解码器。因此本系统的完整帧交付门槛确实是一片缺失整帧不交付，不等于宣称所有JPEG解码器都无法部分显示。")
    qa("ip34", "34个IP分片如何计算？", "50000 B JPEG加20 B应用头和8 B UDP头，IP载荷为50028 B。MTU1500、IPv4头20 B时，非末片载荷1480 B且满足8字节对齐，ceil(50028/1480)=34。")
    qa("mtu", "为何不是1452 B而取1380 B？", "在1500 B、20 B IPv4头、8 B UDP头与20 B应用头假设下，源载荷上限是1452 B。实验保守取1380 B，对应1400 B UDP载荷、1428 B IP包；隧道更低MTU仍需实际探测。")
    qa("sampling", "理论与实测没有完全重合是否失败？", "不是。每点1000帧会有二项抽样波动，图中给出Wilson置信区间。Round 3有35/36个理论点位于逐点95%区间；不保证所有点覆盖，更不能挑选种子直到图看起来完美。")
    qa("baseline_diff", "为什么Round 1与Round 3无FEC数字不同？", "Round 1在2%时实测54.50%，Round 3A新随机子流为51.90%，3B又为53.10%；三者理论都为52.65%。它们是不同批次抽样，不可拼成同一组逐包结果。")
    qa("units", "50 KB、50 KiB和37包有什么关系？", "本实验50 KB明确指50000 B，ceil(50000/1380)=37。50 KiB是51200 B，会产生38片；37片中前36片线上1428 B、末片368 B，共51776 B。")
    qa("load", "利用率不到100%，为什么还排队？", "平均负载90.20%不代表每个短时间窗口都不超额。整帧瞬间入队形成约51.84 kB尖峰，排空约41.42 ms，控制包若落在其后仍需等待；这是突发阻塞而非持续平均过载。")
    qa("17vs18", "理论17.16 ms与实测18.50 ms为什么不相同？", "17.1568 ms的积分公式忽略控制流自负载；实际实验保留1 kHz、0.736 Mbps控制流及有限相位样本。独立低负载20万相位探针与理论误差极小，不能把两个假设混用。")
    qa("priority_bound", "高优包最大等待能无条件保证小于1.1424 ms吗？", "不能。无先行高优积压时只等当前包剩余服务，受单包1.1424 ms约束；一般式还须加先行高优包服务时间。极端高优流会积压甚至饿死视频，本轮只验证指定负载。")
    qa("alpha", "为什么α=0.85没有降到1.5 kB？", "0.8454阈值只针对视频单独运行。保留0.736 Mbps控制流后，平均速率边界约0.9125；实测α=.85峰值4.9266 kB，α=.92/.95为1.5198 kB。不能删除控制流来满足预期。")
    qa("tail", "为何简单峰值公式不准确？", "尾片线上只有368 B，最大积压可能提前发生在第36片。应逐包递推Qi=Li+max(0,Q(i-1)-CBΔ)。α=.8视频单独运行，快捷式约3.127 kB，精确结果4.111 kB。")
    qa("drop", "峰值小于2 kB就证明没有Tail-Drop吗？", "没有。本轮使用无限缓冲，测的是工作量而非溢出丢包。有限队列还受整包准入、MAC开销、CPU时钟和容量波动影响，必须在独立瓶颈链路上测drop计数。")
    qa("starve", "Priority会不会牺牲视频？", "会有代价，因此记录视频完成时间并完整服务所有分片。本负载下α=.95最大帧完成46.57 ms，仍在50 ms周期内；不是任意控制负载下的无饥饿保证，集成时需限额和准入。")
    qa("xf", "XF头到底是20 B还是22 B？", "实际代码!2sIHHHHIH为20 B，8个字段。多写一个H的!2sIHHHHHIH会成为22 B，不匹配实验。源包仍使用VR格式，生产端尚不识别XF，需版本协商后集成。")
    qa("tailrecover", "尾片丢失后如何知道裁剪长度？", "每个XF头带原帧长度、总源片数和实际组长。异或前右补零至1380 B，恢复尾片后按原帧长度裁剪。接收器只用收到的报文字节，不偷用发送端原文作为恢复输入。")
    qa("fec_case", "XOR能恢复几片丢失？", "每组一片校验能恢复该组恰好一片源擦除且校验到达；不同组各丢一片可以同时恢复。同组两片源丢失或一源加校验丢失则失败；纯校验丢失且源全到不影响交付。")
    qa("corruption", "FEC能代替CRC或认证吗？", "不能。这里的XOR模型处理已知擦除，不处理未检测比特错误；CRC能发现误码但不能提供加密或身份认证。后续需分片校验、版本/长度校验和认证分开设计。")
    qa("budget", "37包预算是不是8.284 Mbps？", "37个满长1428 B包槽对应8.45376 Mbps；原50000 B帧因尾片较短实际8.28416 Mbps。预算是保守包槽准入规则，报告分别列出包数和真实字节，不把它当作精确字节整形器。")
    qa("thin", "pc模型等价于真实队列溢出吗？", "不等价。pc=max(0,1-37/M)是按题设独立稀释，只在期望上限流，不保证每帧恰好37包，也不能模拟相关Tail-Drop。图中同时给出无惩罚理论曲线，后续需真实有限队列验证。")
    qa("psnr", "坏帧计0的Expected PSNR是否标准指标？", "不是标准视频PSNR。PSNR本身是对数值，乘交付率是指定的效用评分；标准序列PSNR应先定义坏帧重建/冻结策略再合并MSE。当前未模拟运动或冻结失真。")
    qa("q30", "Q30是否真的只是微小画质损失？", "只能对这张图这样比较：Q55的PSNR为17.7219 dB，Q30为17.5103 dB，差约0.2116 dB。高频噪声场景总体PSNR低，不能据此外推真实救援画面的可辨识度。")
    qa("oracle", "丢包率如何实时估计？", "本轮没有实现估计器，使用理想p_hat=p，是候选集内的上界分析。真实系统需要接收端反馈、滑窗估计、迟滞和安全余量，并测试误估与反馈丢失。")
    qa("unused", "为什么自适应只用27包而不填满37包？", "候选Q为指定离散档，G为无FEC/4/6/8。目标是最大化PSNR×成功率，不是必须填满。更小N降低恢复失败概率，剩余槽未使用；细化Q/G与多校验编码可能改善收益。")
    qa("optimal", "是否证明全局最优？", "只证明在给定一张原图、离散Q/G候选集、独立擦除和理想丢包估计下，枚举得分最大的可行档位。不代表连续质量、所有图像或任意真实信道的全局最优。")
    qa("nat", "8秒心跳是否保证任意NAT不断线？", "不能。8秒是源码配置，真实映射超时未测。若允许连续m次心跳失败，还需(m+1)Thb+抖动小于实测最短NAT超时，同时小于服务端30秒TTL。RFC建议不是本网络实测。")
    qa("tree", "K叉树是否凭空创造带宽？", "不会。K^H只是完整树叶子数；每个内部中继仍需约K倍单流出带宽、入带宽和CPU，层级还增加时延、故障点和调度成本。仓库没有实现树形级联或标准SFU。")
    qa("120", "1 Gbps支持120路是实测吗？", "是单流R0=8.28416 Mbps下的理想除法：floor(1000/R0)=120，不含二层开销和余量。若只用80%预算约96路；未跑120并发、未证实公网出口或CPU可达。")
    qa("integration", "下一步怎么合进主程序？", "先定义版本/能力协商和VR/XF兼容，再把Pacer与限长优先级队列接入发送路径，接收端按帧恢复并设截止时间，最后加入反馈自适应。每步保留原模式回退并做逐包回归，不直接覆盖当前协议。")
    qa("tc", "tc netem怎么验证，为什么不能只加delay？", "需要隔离namespace/veth瓶颈，用rate或整形器设置容量、有限队列限制产生溢出，并区分无线随机擦除与排队drop；抓包、tc -s计数和控制时延联合记录。配置和优先级分类必须独立核验。")
    qa("version", "v2.0已经发布了吗？", "没有。这里的v2.0是目标集成架构。当前仓库是v1.x软件原型加experiments验证，不创建已发布标签，也不把外部v1.2候选补丁当成已合入生产代码。")
    qa("reproduce", "老师如何复现实验？", "在仓库运行Round 1、2、3脚本，JSON包含seed和生产源码哈希，CSV保留逐帧/逐包数据。Round 2基线2000包逐包对齐Round 1；图表由数据生成。运行需相同图像生成算法和依赖版本。")
    qa("security", "用于高危场景还缺什么？", "身份认证、加密、重放防护、资源限额、隐私保护、告警确认及故障降级均需另行验证；当前课程原型不提供安全关键SLA。FEC或房间名不能代替这些机制。")


def build(prs, r1, r2, r3):
    m = r2["schemes"]
    p = r1["parameters"]
    def a(section, title, sub, seconds, speech, questions, evidence="仿真验证"):
        return page(prs, section, title, sub, seconds, speech, questions.split(), evidence)

    # 01–04: 4 minutes, project and verified production foundation.
    s = a("01 项目基底", "面向户外高危巡检与应急救援", "端边云协同 AR 智能眼镜低时延抗丢包通信架构设计", 40,
          "各位老师好，我们汇报的是面向户外高危巡检与应急救援的AR智能眼镜通信架构。项目从第一视角图传和本地、云端AI软件原型出发，本次重点回答两个计网问题：为什么低比例分片丢失会造成大量整帧失效，以及为什么很小的告警包会被大视频帧拖住。接下来用源码参数、数学模型和三轮可复现实验展开。这里的救援场景是设计动机；新调度和纠错机制已在实验中验证，尚未部署到真实眼镜。",
          "scenario evidence version reproduce security", "软件原型 + 仿真验证")
    s.background.fill.fore_color.rgb = rgb("navy")
    for sh in list(s.shapes):
        if sh.has_text_frame:
            for para in sh.text_frame.paragraphs:
                para.font.color.rgb = rgb("white")
    text(s, "低时延抗丢包通信架构设计", .7, 2.25, 11.8, .7, 37, "white", True)
    text(s, "从可运行原型，到可解释的通信模型", .73, 3.15, 10.8, .6, 24, "white")
    for i, (value, label) in enumerate([("51.84 → 1.52 kB", "微突发积压"), ("40.95 → 1.13 ms", "控制包 P99"), ("9.38 → 19.70 fps", "2% 丢包预算实验")]):
        box(s, .73+4.17*i, 4.35, 3.93, 1.5, "white")
        text(s, value, .91+4.17*i, 4.65, 3.55, .45, 23, "teal", True)
        text(s, label, .91+4.17*i, 5.24, 3.55, .3, 15, "muted")
    text(s, "《计算机网络与通信》课程设计  ·  24页 / 25分钟", .75, 6.4, 11.5, .35, 15, "white")

    s = a("01 项目基底", "业务场景：视觉连续性与告警时效性并存", "需求场景；尚未进行消防、巡检或极限运动现场部署", 55,
          "先看需求。在搜救、巡检或极限运动场景中，远程指挥者希望看到连续的第一视角，也希望尽快收到异常状态或控制消息。它们共享上行，却有完全不同的价值：视频允许丢掉过时画面，紧急控制更在乎尾部等待时间，云端语义问答则依赖可靠事务。我们的20帧视频加高频告警是用于比较机制的统一压力条件，并不是已经测出的现场业务负载。原型的真实心率模拟采样只有一赫兹，后面会明确区分。",
          "scenario hr fps tcp security", "需求建模")
    flow(s, [("现场端", "第一视角 / 状态"), ("公网中继", "房间转发"), ("指挥端", "画面 / 字幕")], y=2.05)
    card(s, "连续视觉", "新鲜画面优先\n允许过时帧截止丢弃", .7, 3.7, 3.85, 2.35)
    card(s, "紧急控制", "关注 P95 / P99\n不应等待整帧排空", 4.74, 3.7, 3.85, 2.35, "pale")
    card(s, "语义协同", "按需调用云模型\n可靠事务与失败回退", 8.78, 3.7, 3.85, 2.35)
    caption(s, "双向协同是目标；当前生产视频/字幕以发送端→观看端为主，未实现完整双向指挥闭环。")

    s = a("01 项目基底", "第一阶段：本地快通道 + 云端慢通道", "代码已实现的功能路径，不把历史截图当成网络性能实测", 80,
          "第一阶段的软件基底分为几条路径。图传线程采集画面、JPEG编码、UDP分片，接收端收齐后显示，也可经过房间制公网中继。本地检测可以使用YOLOv8n，依赖不可用时尝试Haar；它承担快速框选。云端GLM按需回答问题，结果可转成字幕和本地语音。右侧是仓库已有HUD截图，证明界面与功能，不证明当前远程链路时延。特别校准一个口径：文本接口遇到429或1113时有备用模型回退，但视觉接口没有同样机制，也没有指数退避。截图里的心率是演示数据，不能作为GT5已接通或真实生命体征证据。",
          "local glm relay hr delay", "代码已实现")
    picture(s, ROOT/"full_hud_preview.jpg", 7.45, 1.94, 5.05, 3.82)
    card(s, "本地快通道", "YOLOv8n → 尝试 Haar\n后台检测 / OpenCV HUD", .7, 1.99, 6.25, 1.90, body_size=18)
    card(s, "云端慢通道", "GLM视觉问答 / 字幕 / TTS\n文本429/1113回退；无指数退避", .7, 4.16, 6.25, 1.9, body_size=18)
    text(s, "历史HUD展示；心率为演示值", 7.6, 5.91, 4.9, .35, 13, "muted")
    caption(s, "来源：glasses_main.py、display_main.py、relay_server.py、ar_overlay.py、brain_api.py。")

    s = a("01 项目基底", "把多模态系统抽象为三类异构流", "真实生产参数与实验压力参数分列，避免混用", 65,
          "从计网角度，我们把复杂应用拆成三类流量。第一类是小消息遥测和控制；原GTP心率包是十一字节，默认本地桥接，模拟采样一赫兹。第二类是高吞吐视频，生产默认十五帧，本轮显式用二十帧和五万字节JPEG。第三类是突发的云问答事务，它的可靠性依赖请求接口，不能混成UDP视频流。为了暴露共享瓶颈问题，排队实验另外注入一千赫兹、六十四字节的控制压力流。两大矛盾由此出现：整帧不可分割的交付条件放大分片丢失，视频集中入队又拖延小包。",
          "hr fps 11b tcp load", "代码参数 + 压力假设")
    table(s, ["流量", "生产路径", "本轮模型", "重点指标"], [
        ["遥测 / 控制", "GTP 11 B；1 Hz采样\n默认本地桥接", "64 B × 1 kHz\nIPv4后92 B", "P99 / Max / Jitter"],
        ["实时视频", "JPEG；默认15 fps\nUDP分片/重组", "50,000 B × 20 fps\nMTU-safe 37片", "FLR / FPS / 积压"],
        ["云端问答", "按需GLM请求\n字幕与TTS", "未纳入共享FIFO\n事务超时另设计", "可靠性 / 服务时延"]], h=3.65, size=17)
    text(s, "两大核心矛盾：分片完整性门槛 × 共享队列突发阻塞", .85, 5.85, 11.6, .55, 24, "teal", True)

    # 05–09: 5.5 minutes, baseline and evidence boundary.
    s = a("02 基线剖析", "证据分层：每一条结论都有明确归属", "原型功能、仿真结果与演进设想，不能互相替代", 45,
          "进入数据之前先说明证据边界。已实现的是软件原型的图传、房间中继、本地检测、云端问答和GTP遥测抽象。三轮新增代码放在experiments，包含真实分片和JPEG解码、虚拟时间调度、XF扩展和质量分配。它们没有改动生产主程序。还未验证的是物理射频、真实内核队列、动态丢包估计和多级中继。后面所有图表都标清假设，避免把仿真的成功率写成实地救援可靠性。",
          "evidence reproduce integration version sampling", "证据边界")
    card(s, "01 代码已实现", "UDP / 房间中继\nYOLO与云问答\nGTP 11 B抽象", .7, 2.02, 3.85, 3.65)
    card(s, "02 本轮仿真验证", "Pacer / 双队列\nXF字节级XOR\nJPEG质量分配", 4.74, 2.02, 3.85, 3.65, "pale")
    card(s, "03 尚待真实集成", "反馈估计器 / 有限队列\nWi-Fi / 4G / 时钟同步\n级联中继 / 安全机制", 8.78, 2.02, 3.85, 3.65)
    caption(s, "Round 1：27,000帧；Round 2：26,000控制包；Round 3：75,000帧。均保存原始CSV。")

    s = a("02 基线剖析", "20 B视频头：从大UDP到显式MTU-safe", "默认 max_datagram=60000，不能误写成默认37个应用分片", 80,
          "这里是源码最关键的发现。视频包头为二十字节，依次是魔数、帧编号、总片数、分片序号、载荷长度和毫秒时间戳。默认数据报上限六万，载荷五万九千九百八十字节，所以五万字节JPEG在应用层只有一个UDP报文。假设IPv4 MTU是一千五百且允许分片，它的五万零二十八字节IP载荷要拆成三十四片。原讲稿曾把五万字节说成超过UDP最大载荷，这不准确。本轮显式把UDP载荷上限设为一千四百，源载荷一千三百八十，得到三十七个应用分片。这个设置在假设MTU下安全，但真实隧道路径仍要探测。",
          "60000 ip34 mtu units 11b", "源码实参 + MTU假设")
    fields = [("magic","2"),("frame_id","4"),("total","2"),("seq","2"),("len","2"),("ts_ms","8")]
    for i, (head, count) in enumerate(fields):
        xx = .7+i*2.03
        box(s, xx, 1.99, 1.87, .94, "navy")
        text(s, head+"  "+count+" B", xx+.05, 2.23, 1.77, .4, 16, "white", True, PP_ALIGN.CENTER)
    equation(s, "L ≤ 1500 − 20 − 8 − 20 = 1452 B  →  取 L = 1380 B", "", y=3.2, h=.86, size=23)
    table(s, ["模式", "应用层N", "底层行为 / 字节账本"], [
        ["默认：UDP载荷上限60,000 B", "1", "假设IPv4 MTU1500、DF=0：34个IP分片"],
        ["实验：UDP载荷上限1,400 B", "37", "36×1428 + 1×368 = 51,776 B/帧"]], y=4.43, h=1.68, widths=[4.1,1.3,6.5], size=17)
    caption(s, "protocol.py: !2sIHHHQ；MTU1500、IPv4无选项、UDP头8 B；真实PMTU/DF行为未测。")

    s = a("02 基线剖析", "死穴一：低包丢失率，放大成高坏帧率", "Round 1A · 3种损失粒度 × 9个梯度 × 1,000帧 = 27,000帧", 75,
          "这张图把分片脆弱性量化了。若每个分片独立丢失概率为p，一帧需要N片全部到达，完整概率就是一减p的N次方。请看百分之二处：三十七片的理论坏帧率是百分之五十二点六五，第一轮实测百分之五十四点五，有效帧率从二十降到九点一。误差来自一千帧的随机抽样，图中附置信区间。橙色曲线是三十四个IP分片的假设模型，不是实测内核抓包。接收程序收齐才解码，所以即使某些JPEG解码器能容忍缺字节，也无法绕过这个交付门槛。",
          "assumption jpeg sampling ip34 baseline_diff")
    figure_page(s, "fig1_baseline_fragility.png", "P_FLR = 1 − (1−p)^N；F_eff = F(1−实测FLR)；p=2%：52.65%理论 / 54.50%实测 → 9.10 fps")
    caption(s, "数据：round1_summary.json；N=1 UDP、N=34假设IP分片、N=37显式应用分片不可混淆。")

    s = a("02 基线剖析", "死穴二：微突发让小告警包等待一整帧", "Round 1B · 10 Mbps共享FIFO · 20 fps视频 + 1 kHz控制压力流", 80,
          "再看微突发。三十七个视频包通过发送循环集中进入队列，一帧线上五万一千七百七十六字节，在十兆链路上需要四十一点四二毫秒排空。忽略控制包自身负载，随机相位到达的平均等待为Tb平方除二T，约十七点一六毫秒。保留每秒一千个九十二字节线上控制包后，实测均值十八点五零，P99四十点九五毫秒，峰值五十一点八四千字节。平均利用率仅百分之九十点二仍会排队，因为平均值掩盖了短时间突发。这是构建的共享FIFO，不是声称原心率已经与视频共用网络。",
          "load 17vs18 hr delay evidence")
    figure_page(s, "fig2_baseline_microburst_queue.png", "T_b = 41.4208 ms；E[W]低负载 = 17.1568 ms；实测 Mean 18.50 / P99 40.95 ms")
    caption(s, "积压含在服剩余字节；1 kB=1000 B；传播5 ms单独计入；本轮未测真实内核缓冲。")

    s = a("02 基线剖析", "优化蓝图：改变入队、出队与可恢复性", "各机制分工清楚；本轮验证接口与算法，尚未合入生产路径", 50,
          "面对两个问题，我们不采用一个万能算法，而是分三处施力。发送端Pacer改变入队时间，避免把整帧集中塞进浅缓冲。瓶颈端双队列改变出队顺序，保护紧急小包。纠错与质量分配改变一帧的源片数和冗余结构，让部分分片丢失仍能恢复，并控制总预算。下一部分先隔离研究调度，后面再隔离研究纠错，不把所有机制同时打开后仅报告一个看不清原因的结果。",
          "orthogonal integration tcp drop optimal", "实验架构")
    flow(s, [("源端 JPEG + Pacer", "控制画质与入队时刻"), ("瓶颈高 / 低队列", "非抢占严格优先级"), ("接收端 XOR-FEC", "按帧恢复 / 截止交付")], y=2.05)
    card(s, "痛点：微突发阻塞", "先用同一到达序列对比调度\nPacing：积压  /  Priority：尾时延", .7, 3.78, 5.8, 2.15, "pale")
    card(s, "痛点：分片雪崩", "再用同一图像比较恢复率\nJPEG源码率 + FEC冗余联合分配", 6.77, 3.78, 5.8, 2.15)

    # 10–14: queueing mathematics and 13 configurations.
    s = a("03 调度攻关", "非抢占优先级：只等正在发送的那个包", "Q_high：控制/告警；Q_low：视频；高优先不打断当前物理服务", 70,
          "首先只改变出队顺序。视频放低优队列，告警放高优队列；网卡空闲后先选高优，但已经开始发送的视频包必须发完。因此一个完整视频分片的服务时间是一千四百二十八字节乘八，再除十兆，得到一点一四二四毫秒。无先行高优积压时，告警只需等待当前包的剩余部分，而不是后面的三十六个视频包。严格表达式还要加上先行高优包的服务时间，所以我们没有宣称任意突发告警都受一点一四毫秒约束。它同样可能过载；后续集成需要准入与限额。",
          "priority_bound starve orthogonal load delay")
    flow(s, [("Q_high", "心率 / 控制 / 告警"), ("严格优先选择", "只在发送完成时决策"), ("共享出口", "不可抢占当前分片")], y=1.98)
    equation(s, "S_max = 1428 × 8 / 10⁷ = 1.1424 ms", "", y=3.48, h=.88, size=29)
    equation(s, "W_prio = R_active + Σ S_high,ahead", "无先行高优积压时：W_prio ≤ 单视频分片服务时间；一般情况下还需加高优队列等待。", y=4.61, h=.88, size=28)

    s = a("03 调度攻关", "Pacing：按真实包长递推，而不是假设等长", "第37片仅368 B；控制负载会移动可排空的α边界", 80,
          "Pacing把一帧的三十七个分片按固定间隔放出，间隔等于alpha乘帧周期除片数。计算峰值时必须考虑每片真实长度：新片到来后的工作量，是它自身长度，加上上一次积压扣除间隔内服务量后的剩余。尾片只有三百六十八字节，最大积压可能提前发生在第三十六片。纯视频时，只要alpha不小于零点八四五四，相邻完整包可依次服务；但加入零点七三六兆控制流，可用于视频的容量下降，平均速率边界约移至零点九一二五。后者是流体近似，最终还要由离散包实验核验。",
          "alpha tail load drop units")
    equation(s, "Δτ = αT/N；Qᵢ = Lᵢ + max(0, Qᵢ₋₁ − C_B Δτ)", "C_B=C/8=1,250,000 B/s；Q_peak=maxᵢQᵢ；总字节数不是总比特数。", y=1.98, h=1.16, size=25)
    card(s, "视频单独运行", "α ≥ 0.845376\n峰值接近一个在服包：1.428 kB", .7, 4.18, 5.8, 2.1, "pale", body_size=20)
    card(s, "保留控制负载", "流体平均速率边界 α ≈ 0.912539\nα=.85并不保证总积压 <2 kB", 6.77, 4.18, 5.8, 2.1, body_size=20)

    s = a("03 调度攻关", "实验2：尾时延与微突发可以分别压下去", "13个配置，每配置2,000控制包；同一份到达时刻，基线逐包对齐Round 1", 70,
          "这张图同时展示两个效果。左图是零到二百毫秒的积压波形，alpha零点六逐渐削峰，零点八五进一步变平，扩展到零点九五才接近一点五二千字节。中图看控制等待的CDF：只有步进时还有多个包积压，而加入优先级后，P99降至一点一三毫秒，降低百分之九十七点二五。右图对比纯视频理论和保留控制负载的实验，清楚展示阈值偏移。本次S3与S4的控制CDF恰好重合，因为它们的高优服务机会一致；不能把两条重合线说成两倍收益。",
          "orthogonal alpha sampling starve drop")
    figure_page(s, "fig3_round2_pacing_priority.png", "S4 α=.85：P99降低97.25%，峰值降低90.50%；扩展α=.92/.95：峰值降低97.07%")
    caption(s, "数据：round2_summary.json；无限队列DES；相同输入下工作量过程与优先级顺序无关。")

    s = a("03 调度攻关", "完整13组方案：保留所有结果，不挑最好看的点", "Peak含在服剩余字节；单位kB=1000 B；全部时延单位ms", 75,
          "这一页保留十三组完整结果，现场只沿三条主线阅读。第一行是基线。只做步进，alpha从零点五增至零点九，积压和等待逐步下降。看突发加优先级这一行：P99已降至一点一二六，但峰值仍是五十一点八四，说明优先级本身不改变总工作量。再看提案alpha零点八五，峰值四点九三；扩展零点九二或零点九五达到一点五二。我们没有隐藏alpha零点八五未达到二千字节的事实。表中还保存Mean、P50、P95、Max和抖动，完整CSV可供老师逐项追溯。",
          "reproduce orthogonal alpha sampling delay")
    labels = ["S1 突发 FIFO", "S2 α=.50 FIFO", "S2 α=.60 FIFO", "S2 α=.70 FIFO", "S2 α=.80 FIFO",
              "S2 α=.85 FIFO", "S2 α=.90 FIFO", "S2 α=.92 FIFO", "S2 α=.95 FIFO",
              "S3 突发 Priority", "S4 α=.85 Priority", "扩展 α=.92 Priority", "扩展 α=.95 Priority"]
    metric_keys = ["peak_buffer_kB", "mean_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms", "jitter_sd_ms"]
    rows = [[label]+[f'{r[k]:.3f}' for k in metric_keys] for label,r in zip(labels,m.values())]
    table(s, ["方案","Peak","Mean","P50","P95","P99","Max","SD"], rows,
          y=1.96, h=4.6, widths=[3.1,1.25,1.25,1.25,1.25,1.25,1.25,1.25], size=13)
    caption(s, "来源：round2_scheme_metrics.csv；不含采集、编码、显示、OS调度；Jitter为排队时延总体标准差。")

    s = a("03 调度攻关", "正交互补：一项管入队，一项管出队", "不是把两项改善简单相乘；结合容量与截止时间决定可用性", 45,
          "用这一页收束调度机制。持续工作的单链路，总积压由累计入队字节减去服务字节决定，与先发哪个包无关。因此同样突发输入下，FIFO和优先级的峰值相同。Pacing改的是入队曲线，Priority改的是谁先享受服务，两者职责互补。这里的效果不是所有负载下缺一不可的定理；强步进在本负载下也能获得较低等待，优先级提供的是隔离能力。alpha零点九五虽增加帧内展开时间，实测最慢帧四十六点五七毫秒，仍在五十毫秒周期内。",
          "orthogonal starve alpha priority_bound drop")
    card(s, "Pacing：削减瞬时积压", "51.840 → 4.927 kB @ α=.85\n51.840 → 1.520 kB @ α=.92/.95\n入队曲线改变", .7, 1.99, 5.8, 3.42, "pale", body_size=22)
    card(s, "Priority：隔离控制等待", "P99 40.949 → 1.126 ms\n降低 97.25%\n总工作量不因此减少", 6.77, 1.99, 5.8, 3.42, body_size=22)
    text(s, "边界：尚未测有限缓冲Tail-Drop；高优过载可能使视频饥饿。", .85, 5.95, 11.55, .55, 20, "muted")

    # 15–20: 6.5 minutes, FEC and source/channel allocation.
    s = a("04 纠错攻关", "XF：可从收到的报文本身完成恢复", "20 B实验校验头；源片继续使用VR格式；生产接收端尚未接入XF", 65,
          "下面解决分片丢失。每四、六或八片源数据组成一组，短片右侧补零到一千三百八十字节，再生成一片按位异或校验。接收端若发现某组恰好少一片源数据且校验到达，就把校验与其余源片异或，得到原字节。为了在尾片丢失时仍知道裁剪长度，XF头携带原帧长度、组首序号和实际组长。请注意实际格式是二十字节，不能多写一个H变成二十二。实验接收器只用收到的报文，不读取发送端原文来恢复；原文只在实验结束后用于核验。",
          "xf tailrecover fec_case corruption xor_rs")
    fields = [("magic",2),("frame_id",4),("N",2),("start",2),("gₘ",2),("L",2),("frame_B",4),("G",2)]
    for i,(head,count) in enumerate(fields):
        xx = .7+i*1.52
        box(s,xx,1.98,1.39,.98,"navy")
        text(s,head+"\n"+str(count)+" B",xx+.04,2.09,1.31,.74,14,"white",True,PP_ALIGN.CENTER)
    text(s, "!2sIHHHHIH  =  20 B", .85, 3.18, 11.6, .5, 28, "teal", True)
    flow(s, [("组内源片", "短片右补零至1380 B"), ("按位 XOR", "每组生成1片校验"), ("单擦除恢复", "裁剪原尾片长度")], y=4.0)
    caption(s, "XF线上整包1428 B：20 B实验头 + 1380 B校验载荷 + 8 B UDP + 20 B IPv4。")

    s = a("04 纠错攻关", "分组概率模型：按实际末组长度计算", "Round 3A · 4种配置 × 9梯度 × 1,000帧 = 36,000帧", 60,
          "一组包含gm个源片和一个校验。成功有两种情况：所有源片都到达，校验丢失也无妨；或者只有一片源数据丢失且校验到达。化简后，组成功率为一减p的gm次方乘上一加gm乘p。各组独立，因此整帧成功率相乘。这里末组可能只有一片，不能强行按G计算。百分之二处，G等于四时理论坏帧率百分之三点四四，实测三点九；G等于六时实测恰为百分之五。每个成功帧都经过真实恢复和JPEG解码，不是只抽一个伯努利结果。",
          "fec_case sampling xor_rs corruption baseline_diff")
    equation(s, "P_FLR,XOR = 1 − ∏ₘ (1−p)^gₘ (1 + gₘp)", "gₘ为实际组长；每组一片校验，不是可恢复任意多片丢失。", y=1.99, h=1.0, size=28)
    subset = [r for g in [0,8,6,4] for r in r3["experiment_3a"] if r["G"] == g and r["p"] == .02]
    rows = [[("无FEC" if not r["G"] else f'G={r["G"]}, K={r["K"]}'),
             f'{r["theory_flr"]:.2%}',f'{r["measured_flr"]:.2%}',f'{r["effective_fps"]:.2f}'] for r in subset]
    table(s, ["固定 N=37","理论FLR","实测FLR","实测FPS"], rows, y=3.83, h=2.26, size=19)
    caption(s, "Round 3A无FEC：51.90%；Round 1：54.50%；独立抽样批次不同，理论同为52.65%。")

    s = a("04 纠错攻关", "真实JPEG标定：源字节缩减才能换出冗余", "512×384同一张原始高频纹理图；PSNR相对未压缩像素，非已损JPEG", 60,
          "纠错不是免费的，因此先标定源编码。表中每个字节数来自实际OpenCV重编码，Q55增加为基准档，仍保留原五万字节帧。降低到Q40，源片从三十七减到二十七，给G等于四的七片校验留下空间。Q30进一步降到二十一片。这张原图高频噪声丰富，PSNR整体只有十七到十九分贝，因此不能把本次小分贝差说成真实救援图像主观上无损。相反，保留Q55又直接叠加十片校验，视频码率就超过十兆，再加控制流将达到十一点三零五兆。",
          "psnr q30 budget naive optimal")
    rows = [[r["quality"],f'{r["jpeg_bytes"]:,}',r["N"],f'{r["source_wire_bytes"]:,}',
             f'{r["source_wire_mbps"]:.3f}',f'{r["psnr_db"]:.3f}'] for r in r3["source_calibration"]]
    table(s, ["Q","JPEG B","N","线上 B/帧","Mbps","PSNR dB"], rows, y=1.98, h=3.96,
          widths=[.7,1.6,.7,1.7,1.1,1.2], size=16)
    text(s, "静态加FEC：37+10=47包；包数超预算27.03%；含控制总需求11.305 Mbps", .78, 6.14, 11.9, .44, 18, "orange", True)
    caption(s, "Q55包含16 B合法COM以保持原基准；其他Q档不填充；线上账本含全部应用/UDP/IPv4头。")

    s = a("04 纠错攻关", "联合分配：在包槽约束下选择Q与G", "是联合参数自适应，不是新发明的联合源信道编码；理想估计 p̂=p", 70,
          "联合策略只在满足三十七个包槽预算的候选中选择质量和组长，目标是PSNR乘理论交付概率最大。无纠错也是候选，K等于零；有纠错时K向上取整。注意这只是一个明确的实验效用，坏帧记零，不是标准序列PSNR，也没有模拟冻结旧帧。对预算超限方案，按题设使用独立稀释模型pc等于一减三十七除总包数，再与无线擦除合成。这个模型只在期望上限流，不是已经测量有限队列Tail-Drop。自适应使用真实p作为理想估计，因此是上界分析，实际反馈迟滞还未实现。",
          "oracle psnr thin unused optimal")
    equation(s, "max_{Q,G}  PSNR(Q) · P_success(N(Q),G,p̂)", "约束：N(Q)+K(N,G) ≤ 37；G∈{无FEC,4,6,8}；无FEC时K=0。", y=1.98, h=1.02, size=26)
    card(s, "预算内：严格候选筛选", "实际JPEG字节 → N(Q)\nK=ceil(N/G) → N+K≤37\n不是强制填满全部包槽", .7, 4.03, 5.8, 2.5, "pale", body_size=20)
    card(s, "超预算：独立擦除惩罚", "p_c = max(0,1−37/(N+K))\np_total = 1−(1−p_wireless)(1−p_c)\n另给无惩罚纯无线理论曲线", 6.77, 4.03, 5.8, 2.5, body_size=18)

    s = a("04 纠错攻关", "实验3：降源码率，换取可用的恢复冗余", "75,000帧真实恢复/解码仿真；图中保留不施加拥塞惩罚的对照曲线", 80,
          "这张图从左到右读。左图是固定三十七个源片的恢复概率验证，G越小，组内单擦除能力带来的保护越强，但校验开销也越大。中图在相同预算规则下比较三策略：灰色无纠错随丢包下跌，红色盲目加冗余受预算惩罚，绿色通过减少源片数保持更高交付率。浅红虚线显示去掉预算惩罚后静态FEC本身仍然有效，避免把拥塞问题归因于纠错。右图显示实际选择的源片和校验片，并非把总数伪造为永远三十七。百分之二处，自适应选择Q30和G4，二十七包得到十九点七帧；百分之十时仍会下降到十二点八八帧，不宣称全程满帧。",
          "naive thin q30 unused sampling")
    figure_page(s, "fig4_round3_fec_adaptation.png", "p=2%：无FEC 9.38 fps / 静态超预算FEC 0.70 fps / 联合分配 19.70 fps")
    caption(s, "线上码率Q55无FEC=8.28416；Q55+10校验=10.56896；Q30+6校验=5.99680 Mbps。")

    s = a("04 纠错攻关", "自适应轨迹：最优解不必用满37个包槽", "39,000帧预算实验；最优性仅限给定图像、候选Q/G和独立擦除模型", 55,
          "把自适应轨迹展开看。零丢包时，Q55无纠错得到二十帧。零点五到一点五个百分点丢包时，选择Q40、二十七源片加七校验，共三十四包。达到百分之二后，目标函数更偏好Q30、二十一源片加六校验，共二十七包；剩余预算没有强制填满。因为档位离散，更多源字节带来的PSNR小增益，可能抵不过整帧成功率损失。这是候选集内的最优选择，并非真实场景的全局最优。下一步必须验证自然图像、运动冻结失真、估计误差和反馈丢失。",
          "unused optimal oracle psnr q30")
    selected = [r for r in r3["experiment_3b"] if r["strategy"] == "joint_adaptation" and r["wireless_p"] in [0,.01,.02,.05,.1]]
    rows = [[f'{r["wireless_p"]:.0%}', f'{r["quality"]} / {r["G"] or "无FEC"}',
             f'{r["N"]}+{r["K"]}',f'{r["offered_wire_mbps"]:.3f}',
             f'{r["effective_fps"]:.2f}',f'{r["measured_reward_db_times_delivery"]:.3f}'] for r in selected]
    table(s, ["无线p","Q* / G*","N+K","线上Mbps","实测FPS","效用评分"], rows, y=1.98, h=3.05, size=18)
    box(s, .7, 5.39, 11.9, 1.23, "pale", "line")
    text(s, "Q55→Q30：本图PSNR下降约0.212 dB，不外推为主观无损。\n评分=PSNR×交付率；并非标准视频PSNR；真实估计器尚未实现。", .94, 5.62, 11.4, .82, 18)

    # 21–24: 200 seconds, conditional scale model and integration.
    s = a("05 演进与总结", "NAT保活：8秒是配置，不是普适保证", "主动注册 + UDP房间转发；不是P2P打洞；映射超时必须实测", 60,
          "回到公网中继。现在两端主动向服务器注册，同一个socket每八秒发送HBT心跳，服务器三十秒未更新就清理。要容忍连续m个保活失败，下一次成功刷新之间大约是m加一倍周期，还要加调度抖动；这个间隔必须小于实测最短NAT超时，也小于服务端TTL。例如容忍两次失败，八秒周期已占二十四秒，留给三十秒TTL的抖动余量不足六秒。RFC给的是NAT行为要求，不是我们网络的测量。当前也没有STUN、ICE直连或标准TURN，不能把房间转发称为已经实现通用打洞。",
          "nat relay delay security reproduce", "代码已实现 + 条件模型")
    flow(s, [("客户端出站注册", "REG| → 公网UDP"), ("每8秒保活", "HBT|，4 B应用载荷"), ("服务端存活表", "TTL=30 s")], y=2.03)
    equation(s, "(m+1)·T_hb + J < min(T_NAT,min, 30 s)", "等价安全周期：T_hb < (min(T_NAT,min,30 s)−J)/(m+1)；m为连续失败次数，J为抖动余量。", y=3.65, h=1.02, size=27)
    text(s, "8秒心跳是否足够，要由目标网络的映射寿命、调度抖动和丢包来验证。", .85, 5.8, 11.65, .65, 23, "teal", True)
    caption(s, "源码：glasses_main.py / display_main.py / relay_server.py；参考：RFC 4787 §4.3。")

    s = a("05 演进与总结", "中继规模化：树形扩展不等于创造带宽", "SFU思想启发的级联设想；当前单进程房间转发不含树路由或标准SFU", 50,
          "单中继复制同一路流给M个观看者，出口需求近似M乘单流速率。按八点二八四兆计算，一吉比特理想出口约一百二十路；若只用百分之八十预算，约九十六路，均不是并发实测。树形级联把复制任务分散到多台服务器，完整K叉树H层叶子数可写成K的H次方。但每个内部节点仍需提供K倍单流出口，网络总复制流量没有消失，还会增加层间时延、故障点和运维成本。仓库目前没有这些机制。",
          "120 tree relay delay security", "演进设想 / 未实测")
    card(s, "单中继模型", "B_out = M · R₀\nR₀ = 8.28416 Mbps\n1 Gbps：理想120路 / 80%预算约96路", .7, 2.0, 5.8, 3.2, "pale", body_size=21)
    card(s, "K叉级联模型", "叶子数 M = Kᴴ\n每个内部节点出带宽 ≥ K·R₀\n额外代价：逐跳时延、故障与调度", 6.77, 2.0, 5.8, 3.2, body_size=21)
    text(s, "示例：K=2，H=7 → 128叶子；需要多级复制节点，而非一台服务器指数扩容。", .8, 5.76, 11.8, .75, 21, "muted")

    s = a("05 演进与总结", "后续实验课：从隔离验证走向真实闭环", "先兼容与观测，再调度与纠错，最后反馈自适应；均为下一阶段计划", 55,
          "后续实验课按四步推进。第一步先定义VR与XF的版本能力协商、分片身份和校验，并补充接收截止时间。第二步把Pacer和有界高低队列接入实际发送路径，核验分类是否真正到达瓶颈出口，而不是只在应用里排了一个队。第三步在隔离的Linux网络命名空间用容量限制、有限队列和netem模拟无线擦除，分别记录排队溢出和随机丢失。第四步加入反馈估计、迟滞与误估测试，再上真实Wi-Fi或4G。全程保留原模式回退，不能把今天的实验脚本直接说成生产协议栈已经完成。",
          "integration tc oracle drop version", "后续集成计划")
    table(s, ["步骤","拟接入位置","实验验收"], [
        ["1 协议兼容","protocol.py / display_main.py","VR/XF协商；尾片恢复；截止交付；回归"],
        ["2 调度接入","glasses_main.py / 中继出口","Pacer实际间隔；有界双队列；高优限额"],
        ["3 真实瓶颈","隔离namespace / veth / netem","10 Mbps容量；有限队列；pcap与tc -s计数"],
        ["4 反馈与实网","接收反馈 / Wi-Fi / 4G","p估计误差；相关丢包；CPU与时钟同步"]], y=2.0, h=3.82, widths=[1.7,3.5,6.8], size=17)
    caption(s, "参考：tc-netem(8)的rate/limit/loss；需要单独的优先级分类和整形验证，不只设置delay。")

    s = a("05 演进与总结", "迭代总结：可运行、可解释、可复现", "v2.0为目标架构命名，尚未发布或完成生产集成", 35,
          "最后总结。v1.0打通UDP视频和房间中继，v1.1补充本地、云端通道及遥测抽象，本轮针对两个通信问题建立了可复现模型：调度把控制等待降至单包尺度，质量与冗余分配在预算内提升可解码帧率。目标v2.0还需要真实集成和有限队列、实网测试。所有数据、原始记录和生成脚本均已保留，欢迎老师就假设、公式和代码追问。我的汇报结束，谢谢。",
          "evidence version reproduce tcp security", "阶段成果 / Q&A")
    table(s, ["阶段","已完成","证据 / 边界"], [
        ["v1.0 原型","UDP JPEG / VR分片 / 房间中继","可运行软件路径；非真实眼镜射频"],
        ["v1.1 抽象","本地检测 / 云问答 / GTP遥测","标准BLE接口；不声称GT5真机打通"],
        ["本轮验证","Pacing / Priority / XF / 联合分配","JSON、CSV、4张图；生产路径未改动"],
        ["v2.0 目标","版本协商 / 调度集成 / 反馈闭环","后续netem有限队列与Wi-Fi/4G实测"]], y=2.0, h=3.4, widths=[1.7,4.3,6], size=17)
    text(s, "THANK YOU  /  问题与讨论", .9, 5.94, 11.5, .65, 30, "teal", True)


def clock(seconds):
    return f"{seconds//60:02d}:{seconds%60:02d}"


def write_speech():
    lines = ["# AIGlass最终25分钟讲稿与答辩手册", "",
             "对应：AIGlass_AR通信架构设计与实验汇报_最终版.pptx；24页。", "",
             "计划总时长25:00，包含口述、指图、读公式与翻页，不包含答辩。每页5个追问答案供备查，勿逐题读出。",
             "讲稿与PowerPoint备注同步。先按页码排练；若超时，表格页只读脚本点名的行，完整数据留作答辩。", "",
             "## 汇报前必须统一的工程口径", "",
             "- 代码已实现：软件UDP图传/房间中继、本地检测与云问答、GTP遥测抽象；云视觉与文本回退范围不同。",
             "- 本轮验证：DES、生产分片/JPEG编解码器、XF扩展；不是实网或真实眼镜射频测试。",
             "- 默认15 fps、max_datagram=60000；实验显式20 fps、max_datagram=1400。",
             "- 20 B XF实际为!2sIHHHHIH；!2sIHHHHHIH是22 B，不是本实验格式。",
             "- v2.0、指数退避、双向指挥、树形级联、真实反馈自适应是后续目标，不声称已实现。",
             "- kB为1000 B；50000 B并未超过65507 B UDP载荷上限。标准PSNR和PSNR×交付率评分分开。", "",
             "## 页序与时间导航", "",
             "| 页 | 主题 | 建议用时 | 累计结束 |", "|---:|---|---:|---:|"]
    elapsed = 0
    for item in SLIDES:
        elapsed += item["seconds"]
        lines.append(f'| {item["page"]:02d} | {item["title"]} | {item["seconds"]}秒 | {clock(elapsed)} |')
    assert elapsed == 1500
    elapsed = 0
    for item in SLIDES:
        start = elapsed
        elapsed += item["seconds"]
        lines += ["", f'## 第{item["page"]:02d}页｜{item["title"]}', "",
                  f'【建议用时】{item["seconds"]}秒；台上计时 {clock(start)}—{clock(elapsed)}。', "",
                  f'【证据标签】{item["evidence"]}。', "",
                  "【上台演讲逐字稿（口语化但专业）】", "", item["speech"], "",
                  "【指图与停顿】先指主结论，再指公式变量或被点名的数据行；保留翻页与老师阅读图表的时间。", "",
                  "【5个高频刁钻问题标准回答预案】", ""]
        for n, key in enumerate(item["questions"], 1):
            q, answer = QA[key]
            lines += [f"**{n}. {q}**", "", answer, ""]
    lines += ["", "## 核心5问：答辩速查", ""]
    for n, key in enumerate(["tcp","60000","orthogonal","xor_rs","naive"], 1):
        q, answer = QA[key]
        lines += [f"### {n}. {q}", "", answer, ""]
    lines += ["## 原始资料与复现", "",
              "- 历史材料：expand_report_ppt.py、汇报讲稿_第一次主题任务.md、第一次汇报PPT。旧结论未经本轮原始数据核对者未沿用。",
              "- Round 1：experiments/round1_baseline_eval.py；27,000帧记录与FIFO原始控制记录。",
              "- Round 2：experiments/round2_pacing_priority_eval.py；13配置、26,000控制包，基线逐包对齐。",
              "- Round 3：experiments/round3_fec_adaptation_eval.py；36,000纯无线帧＋39,000预算帧，531项编解码检查。",
              "- 生成：python experiments/build_final_presentation.py",
              "- 本轮生成不会把Pacer、Priority或XF合入生产代码，不会创建v2.0发布标签。", "",
              "## 协议与工具参考", "",
              "- [RFC 791：IPv4分片格式与重组](https://www.rfc-editor.org/rfc/rfc791)",
              "- [RFC 8085 §3.2：UDP消息大小与分片风险](https://www.rfc-editor.org/rfc/rfc8085#section-3.2)",
              "- [RFC 4787 §4.3：UDP NAT映射刷新](https://www.rfc-editor.org/rfc/rfc4787#section-4.3)",
              "- [RFC 5510：Reed–Solomon擦除码与MDS恢复性质](https://www.rfc-editor.org/rfc/rfc5510)",
              "- [tc-netem(8)：rate、limit与loss模型](https://man7.org/linux/man-pages/man8/tc-netem.8.html)", "",
              "以上参考支持机制解释，不代表目标网络遵循其建议或已经完成目标平台实测。"]
    return "\n".join(lines)+"\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT)
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    summaries = [json.loads((EXP/f"round{n}_summary.json").read_text(encoding="utf-8")) for n in [1,2,3]]
    for filename, checksum in summaries[0]["source_sha256"].items():
        assert hashlib.sha256((ROOT/filename).read_bytes()).hexdigest() == checksum, filename
    assert struct.calcsize("!2sIHHHHIH") == 20
    assert struct.calcsize("!2sIHHHHHIH") == 22
    make_qa()
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(W), Inches(H)
    prs.core_properties.title = "面向户外高危巡检与应急救援的端边云协同AR智能眼镜低时延抗丢包通信架构设计"
    prs.core_properties.subject = "《计算机网络与通信》课程设计 · 原型与Round 1–3确定性实验"
    prs.core_properties.author = "AIGlass课程设计项目组"
    prs.core_properties.keywords = "UDP, Pacing, Priority Queueing, XOR-FEC, JPEG, Evidence"
    build(prs, *summaries)
    assert len(prs.slides) == len(SLIDES) == 24
    assert sum(s["seconds"] for s in SLIDES) == 1500
    elapsed = 0
    for slide, item in zip(prs.slides, SLIDES):
        notes = f'第{item["page"]}页；建议{item["seconds"]}秒；计时{clock(elapsed)}—{clock(elapsed+item["seconds"])}\n证据：{item["evidence"]}\n\n{item["speech"]}'
        slide.notes_slide.notes_text_frame.text = notes
        elapsed += item["seconds"]
        for shape in slide.shapes:
            assert shape.left >= 0 and shape.top >= 0
            assert shape.left+shape.width <= prs.slide_width+Inches(.01)
            assert shape.top+shape.height <= prs.slide_height+Inches(.01)
    ppt_path, md_path = out/PPT_NAME, out/MD_NAME
    prs.save(ppt_path)
    md_path.write_text(write_speech(), encoding="utf-8")
    manifest = {
        "pptx": str(ppt_path), "markdown": str(md_path), "slides": 24, "scheduled_seconds": elapsed,
        "qa_entries_per_page": 5, "total_page_qa_entries": 120,
        "spoken_characters": sum(len(s["speech"]) for s in SLIDES),
        "pages": [{k:v for k,v in s.items() if k != "speech"} for s in SLIDES],
        "input_sha256": {str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in [EXP/f"round{n}_summary.json" for n in [1,2,3]]+
                         [EXP/"fig1_baseline_fragility.png",EXP/"fig2_baseline_microburst_queue.png",
                          EXP/"fig3_round2_pacing_priority.png",EXP/"fig4_round3_fec_adaptation.png",
                          ROOT/"full_hud_preview.jpg",ROOT/"expand_report_ppt.py",ROOT/"汇报讲稿_第一次主题任务.md"]},
        "outputs_sha256": {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in [ppt_path,md_path]},
        "editorial_corrections": [
            "429/1113 text fallback only, no exponential backoff or equivalent visual fallback",
            "XF format !2sIHHHHIH is 20 B, extra H would be 22 B",
            "50000 B does not exceed 65507 B; distinguish application and IP fragmentation",
            "Default 15 fps versus experimental 20 fps; local HR versus stress control",
            "v2.0, tree cascade, real feedback and finite-buffer tests are future work"]}
    (EXP/"final_presentation_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"pptx":str(ppt_path),"markdown":str(md_path),"slides":24,"seconds":elapsed,
                      "page_qa_entries":120,"spoken_characters":manifest["spoken_characters"]},ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
