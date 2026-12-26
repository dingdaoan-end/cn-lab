# AIGlass 端边云协同 AR 低时延抗丢包通信系统 — 全模块集成实测总报告

> 分支：`full-integration`（基于 `jiale` 构建，完整保留 `zhiwu` 基底与 `jiale` 成员 4 原有实验产物）  
> 测试平台：Linux `6.18.65` 非特权五节点 Network Namespace（`unshare -Ur` + `nsenter` + `veth` + `bridge` + `iptables` NAT + `AF_PACKET` libpcap v2.4 抓包）

---

## 一、证据边界与方法论声明

严格遵守课程项目书的学术规范声明：

1. **真实 Linux 内核协议栈证据**：五节点拓扑 `H1 (10.10.1.2) — R1 (10.10.1.1 / 10.10.2.1) — S1 (10.10.2.2 / 10.10.3.1) — {H2 (10.10.3.2), S2 (10.10.3.3)}` 全部运行在真实 Linux `netns + veth`（MTU=1500）之上。以下结果均来自**真实 Linux 内核栈**：
   - IPv4 多跳路由转发、MTU=1500 下 `60 kB` UDP 报文触发的 **34 片内核 `MF=1` IPv4 分片**与接收端内核 `ipfrag_high_thresh` 重组缓存压力；
   - IPv4 头 `IP_TOS / DSCP` 字段（`0xb8` vs `0x00`）在线传输与 `AF_PACKET` 生成的 4 份标准 Wireshark `.pcap` 文件；
   - `R1` 上的 `iptables -t nat MASQUERADE` 与内核 `pfifo` 队列验证。
2. **网关引擎证据边界**：由于本云主机内核（`6.18.65`）未编译 `CONFIG_NET_SCH_NETEM` 与 `CONFIG_NET_SCH_PRIO`，[netns_topo.py](netns_topo.py) 自动探测并在 `R1` 命名空间内启用了实时工作守恒 L3/L4 网关转发引擎（[r1_gateway.py](r1_gateway.py)），提供 10 Mbps 串行化、有限队列 Tail-Drop、DSCP 非抢占严格优先级双队列、Bernoulli / Gilbert-Elliott / 动态阶梯丢包及 NAT 映射老化；若迁移到具备 `sch_netem` 与 `sch_prio` 的标准 Ubuntu/Mininet 主机，`netns_topo.py` 支持直接下发原生 `tc` 规则。

---

## 二、六大子课题独立实测核心数据

### 成员 1：五节点拓扑、分片 PCAP 审计与平台对比

- 脚手架与脚本：[netns_topo.py](netns_topo.py)、[member1_topo_baseline_eval.py](member1_topo_baseline_eval.py)
- 数据与图：[member1/fragmentation_baseline.csv](member1/fragmentation_baseline.csv)、[member1/summary.json](member1/summary.json)、[member1/fig_member1_frag_baseline.png](member1/fig_member1_frag_baseline.png)
- Wireshark 抓包：[pcaps/m1_60kB_ipv4_frag.pcap](pcaps/m1_60kB_ipv4_frag.pcap)、[pcaps/m1_1400B_app_frag.pcap](pcaps/m1_1400B_app_frag.pcap)

**抓包审计结果（5 帧 50,000 B JPEG，MTU=1500）**：
- `max_datagram=60000 B`：共捕获 **170 个 IPv4 包**（**34 片/帧**），其中 `MF=1` 165 片、非零分片偏移 165 片，最大 IP 报文长 1500 B；
- `max_datagram=1400 B`：共捕获 **185 个 IPv4 包**（**37 片/帧**），`MF=1` **0 片**、内核分片 **0 片**，最大 IP 报文长 1428 B。

**分片脆弱性梯度实测（每点 120 帧，真实 Linux 内核重组）**：

| 底层丢包率 $p$ | `60 kB` 内核分片实测 FLR ($N=34$) | `60 kB` 理论 FLR | `1400 B` 应用分片实测 FLR ($N=37$) | `1400 B` 理论 FLR | `1400 B` 有效 FPS (@20) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0% | 0.00% | 0.00% | 0.00% | 0.00% | 20.00 |
| 1% | 25.00% | 28.95% | 28.33% | 31.06% | 14.33 |
| 2% | **84.17%** | 49.69% | 50.83% | 52.65% | 9.83 |
| 5% | **100.00%** | 82.52% | 87.50% | 85.01% | 2.50 |

> **关键实网发现（Python DES 无法捕获的内核现象）**：`p=2% / 5%` 时，`60 kB` 内核 IPv4 分片坏帧率远高于理论 $1-(1-p)^{34}$，这是因为残缺 IP 分片滞留在接收端 Linux 内核重组缓存（默认 30 s 老化）中触发 `ipfrag_high_thresh` 淘汰雪崩；改用 `1400 B` 应用层显式分片后彻底消除内核分片，实测 FLR 精准贴合 $1-(1-p)^{37}$ 且为成员 4 的逐片 XOR 纠错奠定基础。

---

### 成员 2：发送端帧内步进发包器（Packet Pacer）与有限缓冲抗溢出

- 模块与脚本：[../pacer.py](../pacer.py)、[member2_pacer_eval.py](member2_pacer_eval.py)
- 数据与图：[member2/pacer_sweep.csv](member2/pacer_sweep.csv)、[member2/summary.json](member2/summary.json)、[member2/fig_member2_pacer.png](member2/fig_member2_pacer.png)

**10 Mbps 瓶颈、有限队列 `limit=20`（主实验）与 `limit=30`（对照）、20 fps 视频 + 1 kHz 混合控制流实测**：

| 队列上限 `limit` | 流量类型 | 步进占空比 $\alpha$ | Tail-Drop 丢包率 | 峰值队列（包 / kB） | OpenCV 解码 FPS | 帧完成时延均值 (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 20 | 混合流 (视频+1 kHz) | 0.00（突发） | **23.72%** | 20 p / 29.86 kB | **0.00** | — |
| 20 | 混合流 (视频+1 kHz) | 0.60 | 3.26% | 20 p / 19.21 kB | 2.00 | 43.83 |
| 20 | 混合流 (视频+1 kHz) | 0.85 | **0.00%** | 11 p / 7.69 kB | **20.00** | 45.12 |
| 20 | 混合流 (视频+1 kHz) | **0.92** | **0.00%** | **7 p / 4.92 kB** | **20.00** | 45.84 |
| 30 | 混合流 (视频+1 kHz) | 0.00（突发） | 13.47% | 30 p / 44.14 kB | 0.00 | — |
| 30 | 混合流 (视频+1 kHz) | **0.92** | **0.00%** | **5 p / 3.13 kB** | **20.00** | 45.81 |

> **结论**：浅缓冲 `limit=20` 下整帧突发（`α=0.0`）直接导致 23.72% Tail-Drop 与 0 fps 画面彻底瘫痪；启用 `α=0.92` 步进整形后 Tail-Drop 归零、解码满帧 20.0 fps、峰值积压压缩 83%~93%，且帧末包完成时延 45.8 ms 仍在 50 ms 周期以内，实证了混合流临界平滑阈值右移（`0.8454 → 0.9125`）。

---

### 成员 3：DSCP 标记与非抢占严格优先级双队列

- 模块与脚本：[../qos.py](../qos.py)、[member3_qos_prio_eval.py](member3_qos_prio_eval.py)
- 数据与图：[member3/qos_delay_summary.csv](member3/qos_delay_summary.csv)、[member3/summary.json](member3/summary.json)、[member3/fig_member3_qos_ecdf.png](member3/fig_member3_qos_ecdf.png)
- Wireshark 抓包：[pcaps/m3_dscp_qos.pcap](pcaps/m3_dscp_qos.pcap)（实测捕获 `TOS 0x00=296`、`TOS 0xb8=36`）

**10 Mbps 满载 20 fps 突发视频 + 64 B 高优心率告警流（`DSCP EF 0xb8`）排队时延实测**：

| 控制流频率 | FIFO Mean (ms) | FIFO P99 (ms) | FIFO Jitter SD | Strict Priority Mean (ms) | Strict Priority P99 (ms) | P99 降幅 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 Hz | 19.781 | 39.499 | 12.000 | 0.410 | **1.011** | **-97.44%** |
| 100 Hz | 17.653 | 40.493 | 13.200 | 0.526 | **1.041** | **-97.43%** |
| 500 Hz | 18.006 | 40.935 | 13.219 | 0.517 | **1.055** | **-97.42%** |
| 1000 Hz | 18.429 | 40.413 | 12.877 | 0.521 | **1.083** | **-97.32%** |

> **结论**：10~1000 Hz 全梯度下，非抢占严格优先级将控制包 P99 排队时延稳定压制在 **1.01~1.08 ms**（全部严格低于单分片剩余服务时间理论界 $S_{\max} = 1.1424\text{ ms}$），抖动下降 **97.0%**；当高优过载推高至 5000 Hz（3.68 Mbps）时，高优队列开始自排队（P99 升至 4.02 ms）且挤压低优队列触发 55 包丢弃，明确了高优准入边界。

---

### 成员 4：20 B XF 分组 XOR-FEC 与帧内交织（保留 `jiale` 分支全部成果）

- 模块与报告：[../protocol.py](../protocol.py)、[member4_results.md](member4_results.md)、[member4/fig_member4_decode_fps.png](member4/fig_member4_decode_fps.png)
- 核心结论：2% 独立丢包下无 FEC 仅 **9.95 fps**，开启 `G=4` 分组异或提升至 **19.60 fps**；2% Gilbert-Elliott 突发丢包（平均突发 4 包）下，单开 `G=4` 为 **16.85 fps**，叠加帧内 round-robin 交织进一步提升至 **19.75 fps**；XOR+交织单帧 CPU 仅 **0.129 ms**（远低于 JPEG 编解码）。在盲测加固中已顺手修复畸形超长末片防护与迟到冗余 `XF` 幽灵超时计数问题，原有 7 项 `test_xf_fec.py` 全部绿灯。

---

### 成员 5：基于 EWMA 反馈的源—信道联合自适应闭环

- 模块与脚本：[../adaptive.py](../adaptive.py)、[member5_ewma_adaptive_eval.py](member5_ewma_adaptive_eval.py)
- 数据与图：[member5/stepped_timeseries.csv](member5/stepped_timeseries.csv)、[member5/summary.json](member5/summary.json)、[member5/fig_member5_adaptive.png](member5/fig_member5_adaptive.png)

**40 秒四阶段阶梯恶化信道实测（`H1 → R1 (10 Mbps/limit=30) → S1 Relay (反向 FB) → H2`，800 帧）**：

| 策略 | 0–10 s (0%) | 10–20 s (2%) | 20–30 s (5%) | 30–40 s (1%) | 全程均 FPS | 队列 Tail-Drop | 预算违约 | 切档次数 | EWMA MAE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 固定高画质 (`Q=55`, 无 FEC) | 18.9 | 8.9 | 4.3 | 12.7 | 11.20 | 0 | 0 | 0 | — |
| 超预算静态 FEC (`Q=55, G=4`, 47 包) | 15.9 | 14.0 | 9.3 | 15.7 | 13.72 | **2,076** | 超 37 预算 | 0 | — |
| 自适应闭环（无迟滞对照） | 19.2 | 19.4 | 17.8 | 19.8 | 19.05 | 0 | 0 | 3 | 0.34% |
| **EWMA + 迟滞防振荡联合自适应** | **19.7** | **19.2** | **17.8** | **19.9** | **19.15** | **0** | **0** | **2** | **0.51%** |

> **结论**：中继端共精准反向转发 100 个 20 B `FB` 反馈包；自适应闭环在 5% 强丢包段保持 **17.8 fps**（是固定高画质的 **4.14 倍**），同时全程 **0 队列溢出**、**0 次超出 37 包预算**，迟滞驻留机制将无效切档次数由 3 次压降至 2 次。

---

### 成员 6：公网中继 NAT 保活、多路扩展、AEAD 加密脱敏与云端 429 熔断

- 模块与脚本：[../security.py](../security.py)、[../brain_api.py](../brain_api.py)、[../relay_server.py](../relay_server.py)、[member6_relay_security_eval.py](member6_relay_security_eval.py)
- 数据与图：[member6/nat_keepalive.csv](member6/nat_keepalive.csv)、[member6/multiviewer_scaling.csv](member6/multiviewer_scaling.csv)、[member6/encryption_privacy.csv](member6/encryption_privacy.csv)、[member6/fig_member6_security_resilience.png](member6/fig_member6_security_resilience.png)

1. **NAT 映射老化（15 s / 30 s）与 8 s 心跳保活**（同时验证真实 `iptables MASQUERADE`）：
   - `NAT=15 s, HBT=8 s`：**0 次老化掉线**，40/40 下行探针全收；
   - `NAT=15 s, HBT=18 s`（反例）：触发 **1 次 NAT 映射老化**，中断 **1.502 s** 后客户端自动触发重注册，重连耗时 **1.327 ms**；
   - `NAT=30 s, HBT=8 s`：32 s 周期内 **0 次 NAT 老化**，中断 **0.0 s**。
2. **多路并发拉流出口带宽扩展**：1 / 2 / 4 / 8 / 16 路并发观看端实测中继出口带宽线性增长：**8.49 → 16.97 → 33.94 → 67.86 → 135.80 Mbps**，全部 **100.0% 报文送达**（验证单机中继万级扩容需采用房区调度 + 树形 SFU 分发）。
3. **传输加密与 HUD 隐私脱敏开销对比（50,000 B JPEG，外层严格 ≤ 1400 B 零 IP 分片）**：

| 方案 | 单包开销 | 内层上限 | 50 kB 分片数 (相对 37 预算) | 20 fps 线上码率 | 加解密 CPU (ms/帧) | 隐私脱敏 CPU (ms/帧) | 篡改拒绝率 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 明文 (`none`) | 0 B | 1400 B | 37 (+0) | 8.284 Mbps | 0.016 | 0.000 | 0% |
| `XOR-CTR` (纯 Python) | 16 B | 1384 B | 37 (+0) | 8.379 Mbps | 5.883 | 0.001 | 0% |
| **`ChaCha20-Poly1305`** | **32 B** | **1368 B** | **38 (+1)** | **8.486 Mbps** | **0.376** | 0.001 | **100%** |
| **`ChaCha20-Poly1305 + HUD 脱敏`** | **32 B** | **1368 B** | **38 (+1)** | **8.486 Mbps** | **0.647** | **1.376** | **100%** |

> **工程优选结论**：工业级 AEAD `ChaCha20-Poly1305` 不仅提供 100% 篡改拒绝与滑动窗口防重放，且因底层 C/OpenSSL 加速，加解密速度比纯 Python XOR 流加密快 **15 倍**（0.376 ms vs 5.883 ms/帧），仅多占用 1 个分片槽（+2.44% 码率），叠加视觉隐私模糊与心率分级脱敏后总增量仅 ~2.02 ms/帧。

4. **S2 云端 Mock GLM HTTP 429 指数退避与熔断器**：实测完整走通 4 阶段——正常 `200 OK` → 主模型 `429` 自动回退备模成功 → 全线过载触发带抖动指数退避并跳闸 `CLOSED → OPEN`（后续 3 次请求直接本地短路降级，耗时 `< 0.1 ms`）→ 冷却后 `HALF_OPEN` 探针成功自愈回 `CLOSED`。

---

## 三、六模块全链路联合集成压测结果

- 脚本与产物：[e2e_system_demo.py](e2e_system_demo.py)、[e2e_integration/e2e_comparison.csv](e2e_integration/e2e_comparison.csv)、[e2e_integration/fig_e2e_comparison.png](e2e_integration/fig_e2e_comparison.png)、[pcaps/e2e_integrated.pcap](pcaps/e2e_integrated.pcap)
- 测试条件：五节点 `H1 → R1 (10 Mbps / limit=30 / 0%→2%→5%→1% 阶梯丢包) → S1 Relay → H2 & S2`，同时叠加 20 fps 视频 + 200 Hz 紧急心率告警 + S2 HTTP 429 视觉问答。

| 核心指标 | 原始基线（突发 + FIFO + 无 FEC + 明文） | 完整协同架构（6 大模块全开） | 综合改善 |
| --- | ---: | ---: | ---: |
| **有效 OpenCV 解码帧率** | **0.12 fps**（2 帧） | **19.25 fps**（308 / 320 帧） | **+160×** |
| **网关有限缓冲 Tail-Drop** | 14.53% | **0.00%** | **清零** |
| **网关队列峰值积压** | 44.12 kB | **15.37 kB** | **-65.2%** |
| **紧急控制包 P99 排队时延** | 31.57 ms | **0.981 ms**（`< 1.1424 ms`） | **-96.9%** |
| **XF-FEC 现场恢复分片数** | 0 | **135 片** | 实时纠错 |
| **EWMA 反向反馈 / 自适应切档** | 0 / 0 | **80 包 / 3 次** | 闭环跟踪 |
| **ChaCha20-Poly1305 加密包 / 认证失败** | 0 / 0 | **12,929 包 / 0 失败** | 零误报防篡改 |
| **S2 云端 429 自动回退成功率** | 3 / 3 | **3 / 3** | 稳定容错 |
| **Wireshark `.pcap` 线上抓包验证** | — | `SE=443, FB=2, DSCP 0xb8=98, 0x00=351` | 线上可验 |

---

## 四、独立盲测与全量回归验证

除原有单元测试外，已通过独立子 Agent（`Blind QA Auditor`）编写并执行对抗性盲测套件 [../test_blind_audit.py](../test_blind_audit.py)，覆盖真实生产 CLI 多进程联调（`relay_server.py` + `glasses_main.py` + `display_main.py`）、AEAD 报头/载荷逐字节位翻转、重放攻击拦截、畸形分片模糊测试、50 点预算不变量扫描以及 4 份 `.pcap` 原始二进制核验。盲测发现并闭环修复了 4 处边界缺陷（中继态独立遥测套接字注册、直连态反馈目标地址保护、畸形超长末片 XOR 防护、滑动防重放窗口与迟到冗余 XF 去重），最终 **59 / 59 项测试全部通过**。

---

## 五、一键复现命令

```bash
# 1. 全量单元测试 + 独立盲测审计（59 项）
python3 -m unittest test_xf_fec.py test_all_modules.py test_blind_audit.py -v
python3 -m unittest discover -s versions/v1.1_watch -p "test_*.py" -v

# 2. 五节点 Linux netns 虚拟拓扑自检
python3 experiments/netns_topo.py selftest

# 3. 六人分项实测与全链路联调
python3 experiments/member1_topo_baseline_eval.py --frames 120
python3 experiments/member2_pacer_eval.py --frames 80
python3 experiments/member3_qos_prio_eval.py --duration 3.0
python3 experiments/member4_xf_eval.py --frames 400 --budget-frames 400
python3 experiments/member5_ewma_adaptive_eval.py --duration 40.0
python3 experiments/member6_relay_security_eval.py --nat-scale 1.0
python3 experiments/e2e_system_demo.py --duration 16.0
```
