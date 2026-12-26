# 第二阶段 GTP/1.0 可穿戴遥测 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 完成可复现的 GTP/1.0 心率遥测与 AR HUD 闭环，并以真实生成的实验数据制作第二阶段 Word 和 5 分钟 PPT。

**Architecture:** 所有遥测源通过 `GtpTelemetryBridge` 进入 GTP 编码、信道传输、CRC/长度校验和解码流程，再由回调更新 HUD。独立实验运行器复用协议与节流逻辑，用固定种子模拟丢包、误码和抖动，产出可追溯的 CSV、JSON 和图表。

**Tech Stack:** Python 3.12、标准库 `unittest`、OpenCV、NumPy、Pillow、matplotlib、python-docx、PptxGenJS、PowerPoint COM（Windows 渲染验证）。

**Spec:** `docs/superpowers/specs/2026-09-23-stage2-telemetry-design.md`

## Global Constraints

- 不声称华为 GT5 真机已经接入，所有本阶段量化结果标注为固定种子的模拟信道实验。
- 原始文件 `D:/Users/第一次汇报设计报告_基于UDP的AR实时图传系统.docx` 与 `D:/Users/第一次汇报_基于UDP的AR实时图传.pptx` 不得覆盖。
- 新遥测路径必须真实执行 GTP 编码与解码，禁止直接把模拟数值写入 HUD。
- 实验数据只能来自程序生成的 JSON/CSV；Word 和 PPT 不得出现无法追溯的数字。
- 新代码使用测试先行；每个新行为必须先观察到预期失败，再编写最小实现。

---

### Task 1: 统一 GTP 遥测桥接层

**Files:**
- Modify: `versions/v1.1_watch/telemetry.py`
- Create: `versions/v1.1_watch/test_telemetry.py`

**Interfaces:**
- Consumes: `gtp.encode_hr`, `gtp.encode_batt`, `gtp.unpack`
- Produces: `TelemetryStats`, `GtpTelemetryBridge.emit_hr(bpm, now=None)`, `GtpTelemetryBridge.emit_batt(pct, now=None)`

- [ ] **Step 1: 写心率往返的失败测试**

```python
def test_bridge_delivers_hr_only_after_gtp_roundtrip(self):
    seen = []
    bridge = telemetry.GtpTelemetryBridge(on_hr=seen.append)
    frame = bridge.emit_hr(108, now=1000.0)
    self.assertEqual(seen, [108])
    self.assertEqual(gtp.unpack(frame)["payload"], b"\x6c")
    self.assertEqual(bridge.stats.frames_received, 1)
```

- [ ] **Step 2: 运行测试并确认因 `GtpTelemetryBridge` 不存在而失败**

Run: `python versions/v1.1_watch/test_telemetry.py -v`

- [ ] **Step 3: 最小实现桥接层与统计对象**

```python
@dataclass
class TelemetryStats:
    frames_generated: int = 0
    frames_sent: int = 0
    frames_received: int = 0
    frames_dropped: int = 0
    frames_corrupted: int = 0
    frames_rejected_crc: int = 0
    bytes_sent: int = 0
```

`GtpTelemetryBridge.__init__(on_hr=None, on_batt=None, channel=None)` 接收一个可选的
`channel(frame: bytes) -> bytes | None` 可调用对象；`emit_hr(bpm, now=None) -> bytes`
和 `emit_batt(pct, now=None) -> bytes` 返回发送前的原始 GTP 帧。桥接层先编码，
再调用信道，最后执行 `gtp.unpack`。只有解码成功才调用业务回调。

- [ ] **Step 4: 增加丢包、CRC 拒绝和电量测试并逐个走红绿循环**

```python
def test_dropped_frame_never_reaches_callback(self):
    seen = []
    bridge = telemetry.GtpTelemetryBridge(
        on_hr=seen.append, channel=lambda frame: None)
    bridge.emit_hr(90, now=1000.0)
    self.assertEqual(seen, [])
    self.assertEqual(bridge.stats.frames_dropped, 1)

def test_corrupted_frame_is_counted_and_rejected(self):
    def corrupt(frame):
        damaged = bytearray(frame)
        damaged[gtp.HEADER.size] ^= 0x01
        return bytes(damaged)
    seen = []
    bridge = telemetry.GtpTelemetryBridge(
        on_hr=seen.append, channel=corrupt)
    bridge.emit_hr(90, now=1000.0)
    self.assertEqual(seen, [])
    self.assertEqual(bridge.stats.frames_rejected_crc, 1)

def test_battery_uses_same_gtp_path(self):
    seen = []
    bridge = telemetry.GtpTelemetryBridge(on_batt=seen.append)
    frame = bridge.emit_batt(84, now=1000.0)
    self.assertEqual(seen, [84])
    self.assertEqual(gtp.unpack(frame)["type"], gtp.TYPE_BATT)
```

- [ ] **Step 5: 运行协议和桥接测试**

Run: `python versions/v1.1_watch/test_gtp.py && python versions/v1.1_watch/test_telemetry.py -v`

Expected: 原 7 项协议测试和新增桥接测试全部通过。

### Task 2: 确定性模拟源与 BLE 统一入口

**Files:**
- Modify: `versions/v1.1_watch/telemetry.py`
- Modify: `versions/v1.1_watch/test_telemetry.py`
- Modify: `versions/v1.1_watch/hr_hud_full.py`

**Interfaces:**
- Consumes: `GtpTelemetryBridge`
- Produces: `generate_hr_trace(count, seed, base=96.0) -> list[int]`、为现有 `SimSource` 和 `BleHrSource` 构造函数增加关键字参数 `seed=20260923` 与 `bridge=None`

- [ ] **Step 1: 写固定种子可复现的失败测试**

```python
def test_hr_trace_is_reproducible(self):
    a = telemetry.generate_hr_trace(20, seed=20260923)
    b = telemetry.generate_hr_trace(20, seed=20260923)
    self.assertEqual(a, b)
    self.assertEqual(len(a), 20)
```

- [ ] **Step 2: 运行并确认函数缺失导致失败**

Run: `python versions/v1.1_watch/test_telemetry.py -v`

- [ ] **Step 3: 实现确定性心率序列并让 `SimSource` 复用**

使用局部 `random.Random(seed)`，避免污染全局随机状态；每步为 `[-2, 2]` 游走并以 `0.05` 系数回归基准值，限制在 62–148 bpm。

- [ ] **Step 4: 写 BLE 回调必须经过桥接层的失败测试**

构造 `BleHrSource` 和记录型桥接器，调用 `_wrap_hr` 返回的处理器，验证处理器调用 `bridge.emit_hr` 而不是直接调用 `on_hr`。

- [ ] **Step 5: 修改 `SimSource` 与 `BleHrSource` 统一使用桥接器**

`SimSource` 对节流后样本调用 `bridge.emit_hr`；`BleHrSource` 的标准 BLE 回调也调用同一方法。HUD 通过桥接成功回调更新心率和帧数。

- [ ] **Step 6: 为 HUD 添加 `--seed` 并运行全部测试**

Run: `python versions/v1.1_watch/test_telemetry.py -v`

Expected: 固定种子测试、模拟源测试与 BLE 回调测试通过。

### Task 3: 可配置劣化信道与实验运行器

**Files:**
- Create: `versions/v1.1_watch/experiment.py`
- Create: `versions/v1.1_watch/test_experiment.py`
- Create: `versions/v1.1_watch/run_stage2_experiment.py`
- Modify: `requirements.txt`

**Interfaces:**
- Consumes: `gtp.DeltaThrottle`, `GtpTelemetryBridge`, `generate_hr_trace`
- Produces: `TransmissionResult`, `ImpairedChannel.transmit(frame)`, `ExperimentConfig`, `run_experiment(config)`, `write_artifacts(results, output_dir)`

- [ ] **Step 1: 写无损信道失败测试**

```python
def test_lossless_channel_delivers_identical_frame(self):
    channel = experiment.ImpairedChannel(seed=7)
    result = channel.transmit(b"abcdef")
    self.assertEqual(result.frame, b"abcdef")
    self.assertFalse(result.dropped)
    self.assertFalse(result.corrupted)
```

- [ ] **Step 2: 运行并确认模块缺失导致失败**

Run: `python versions/v1.1_watch/test_experiment.py -v`

- [ ] **Step 3: 实现确定性信道**

使用局部随机数生成器。丢包时返回 `frame=None`；误码时只翻转载荷区域一个字节位，保留旧 CRC，从而保证解码器能够检出；延迟只记录逻辑毫秒值，不在测试中休眠。

- [ ] **Step 4: 写实验指标失败测试**

```python
def test_lossless_experiment_delivers_every_sent_packet(self):
    cfg = experiment.ExperimentConfig(
        name="lossless", samples=50, throttle=False, seed=7)
    summary = experiment.run_experiment(cfg)["summary"]
    self.assertEqual(summary["packets_sent"], 50)
    self.assertEqual(summary["packets_delivered"], 50)
    self.assertEqual(summary["delivery_rate_pct"], 100.0)

def test_crc_detects_every_injected_corruption(self):
    cfg = experiment.ExperimentConfig(
        name="corrupt", samples=20, throttle=False,
        corruption_rate=1.0, seed=7)
    summary = experiment.run_experiment(cfg)["summary"]
    self.assertEqual(summary["packets_corrupted"], 20)
    self.assertEqual(summary["packets_rejected_crc"], 20)
    self.assertEqual(summary["crc_detection_pct"], 100.0)

def test_throttle_sends_fewer_packets_than_full_stream(self):
    full = experiment.run_experiment(experiment.ExperimentConfig(
        name="full", samples=300, throttle=False, seed=7))["summary"]
    reduced = experiment.run_experiment(experiment.ExperimentConfig(
        name="reduced", samples=300, throttle=True, seed=7))["summary"]
    self.assertLess(reduced["packets_sent"], full["packets_sent"])

def test_same_seed_produces_identical_summary(self):
    cfg = experiment.ExperimentConfig(
        name="repeat", samples=100, throttle=True,
        loss_rate=0.1, corruption_rate=0.05, seed=7)
    self.assertEqual(
        experiment.run_experiment(cfg)["summary"],
        experiment.run_experiment(cfg)["summary"])
```

- [ ] **Step 5: 实现 `run_experiment`**

对每个生成样本应用节流器；发送帧通过桥接器与信道；记录逐样本状态和汇总指标。P95 使用排序后最近秩法计算，避免引入额外统计依赖。

- [ ] **Step 6: 实现制品输出**

`write_artifacts` 输出：

- `stage2_experiment_records.csv`
- `stage2_experiment_summary.json`
- `stage2_experiment_results.png`

PNG 包含“各场景发送/交付包数”和“带宽节省/CRC 检出率”两张子图。

- [ ] **Step 7: 实现命令行入口并运行实验**

Run: `python versions/v1.1_watch/run_stage2_experiment.py --output docs/stage2_results`

Expected: 五个场景完成，三个制品生成，控制台输出摘要表。

- [ ] **Step 8: 运行实验测试**

Run: `python versions/v1.1_watch/test_experiment.py -v`

Expected: 所有实验行为测试通过。

### Task 4: HUD 自检与第二阶段运行说明

**Files:**
- Modify: `versions/v1.1_watch/hr_hud_full.py`
- Modify: `versions/v1.1_watch/README.md`
- Modify: `README.md`
- Create: `versions/v1.1_watch/test_hud_selftest.py`

**Interfaces:**
- Consumes: 统一后的 `SimSource`、`GtpTelemetryBridge`
- Produces: 可配置 `--selftest-output` 的 HUD 自检、第二阶段统一运行命令

- [ ] **Step 1: 写 HUD 自检失败测试**

测试通过子进程运行：

```text
python hr_hud_full.py --source none --hr-source sim --seed 20260923 --selftest --selftest-output <temp.png>
```

断言退出码为 0、PNG 存在、尺寸为 640×480。

- [ ] **Step 2: 运行并确认当前程序不支持新参数而失败**

Run: `python versions/v1.1_watch/test_hud_selftest.py -v`

- [ ] **Step 3: 添加 `--seed` 和 `--selftest-output`**

自检等待首个遥测帧与检测器完成，绘制 HUD 后保存到指定路径；输出行包含 `GTP frames:`。

- [ ] **Step 4: 更新说明文档**

README 明确第二阶段推荐命令、模拟实验含义、BLE 接口边界和输出文件位置。纠正旧文档中“HUD 接入是下一步”的过期表述。

- [ ] **Step 5: 运行自检与完整测试集**

Run: `python versions/v1.1_watch/test_hud_selftest.py -v`

Run: `python -m unittest discover -s versions/v1.1_watch -p 'test_*.py' -v`

### Task 5: 生成和核验实验制品

**Files:**
- Create: `docs/stage2_results/stage2_experiment_records.csv`
- Create: `docs/stage2_results/stage2_experiment_summary.json`
- Create: `docs/stage2_results/stage2_experiment_results.png`
- Create: `docs/stage2_results/stage2_hud_preview.png`

**Interfaces:**
- Consumes: Task 3 实验入口、Task 4 HUD 自检
- Produces: Word/PPT 的唯一量化数据源与视觉素材

- [ ] **Step 1: 运行固定配置实验**

Run: `python versions/v1.1_watch/run_stage2_experiment.py --output docs/stage2_results --seed 20260923 --samples 300`

- [ ] **Step 2: 运行 HUD 自检**

Run: `python versions/v1.1_watch/hr_hud_full.py --source none --hr-source sim --seed 20260923 --selftest --selftest-output docs/stage2_results/stage2_hud_preview.png`

- [ ] **Step 3: 核验数据一致性**

重新运行实验到临时目录，对两个 `stage2_experiment_summary.json` 计算 SHA-256；哈希必须一致。检查每个场景 `samples_generated=300`，无损场景 `delivery_rate_pct=100`，误码场景 `crc_detection_pct=100`。

### Task 6: 续写第二阶段 Word 设计报告

**Files:**
- Read: `D:/Users/第一次汇报设计报告_基于UDP的AR实时图传系统.docx`
- Create: `D:/Users/第二次汇报设计报告_基于GTP的可穿戴遥测与AR_HUD.docx`

**Interfaces:**
- Consumes: 设计规范、实验 JSON/CSV、实验图表、HUD 截图
- Produces: 保留第一阶段全文并分页追加第二阶段的 Word 文档

- [ ] **Step 1: 从原 Word 创建新副本，不覆盖源文件**

使用 `python-docx` 打开原文档，在末尾加入分页符和“第二阶段设计报告”封面。

- [ ] **Step 2: 追加第二阶段正文**

正文结构：摘要与关键词、1 科学问题、2 需求分析、3 GTP/1.0 协议设计、4 系统实现、5 实验设计、6 结果分析、7 阶段总结与边界。表格数字直接读取 JSON，插入实验图和 HUD 图。

- [ ] **Step 3: 结构与内容校验**

使用 `python -m markitdown` 提取成 Markdown，确认第一阶段和第二阶段标题均存在，且报告中的关键数字与 JSON 一致。

- [ ] **Step 4: 渲染并逐页检查**

通过 Word/PowerPoint COM 或 Office 转换器导出 PDF，再转成逐页 JPG。检查分页、表格、图片、页边距、孤行和文字截断；发现问题后修复并重新渲染。

### Task 7: 制作第二阶段 5 分钟 PPT

**Files:**
- Read: `D:/Users/第一次汇报_基于UDP的AR实时图传.pptx`
- Create: `D:/Users/第二次汇报_基于GTP的可穿戴遥测与AR_HUD.pptx`
- Create: `D:/Users/aiglass_stage2_work/build_stage2_ppt.js`

**Interfaces:**
- Consumes: 实验结果图、HUD 图、设计规范、第一阶段视觉基调
- Produces: 8 页、带演讲者备注、约 5 分钟的独立汇报 PPT

- [ ] **Step 1: 用 PptxGenJS 建立 16:9 母版与视觉系统**

主色使用华科深蓝，辅色使用青绿色表示遥测、橙色表示异常；安全字体使用 Arial/Calibri。禁止使用装饰性边条或标题下划线。

- [ ] **Step 2: 制作八页内容并添加备注**

每页至少一个图形化元素；第 4 页绘制 GTP 帧结构，第 5 页绘制端到端流程，第 7 页插入实验图，第 8 页明确模拟实验边界。备注总字数控制在约 900–1100 中文字。

- [ ] **Step 3: 内容与结构校验**

Run: `python -m markitdown D:/Users/第二次汇报_基于GTP的可穿戴遥测与AR_HUD.pptx`

Run: `python <pptx-skill>/scripts/office/validate.py D:/Users/第二次汇报_基于GTP的可穿戴遥测与AR_HUD.pptx`

- [ ] **Step 4: 渲染并逐页检查**

导出 8 张 1280×720 JPG，逐页检查文字溢出、元素重叠、对比度、边距、图表可读性和占位符残留；修复后重新导出全套页面。

### Task 8: 最终完成审计

**Files:**
- Verify: 项目代码、实验制品、Word、PPT

- [ ] **Step 1: 运行完整测试和实验复现检查**

Run: `python -m unittest discover -s versions/v1.1_watch -p 'test_*.py' -v`

Run: `python versions/v1.1_watch/run_stage2_experiment.py --output <temp> --seed 20260923 --samples 300`

- [ ] **Step 2: 校验两个 Office 文件可打开且内容完整**

运行 DOCX/PPTX 结构校验与 MarkItDown 内容检查；确认源文件哈希没有变化。

- [ ] **Step 3: 检查 Git 状态和交付清单**

确认仓库只包含第二阶段相关代码、测试、文档和实验制品；列出 Word、PPT 的绝对路径以及测试总数。
