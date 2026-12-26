# 第二阶段：GTP/1.0 可穿戴遥测与 AR HUD

本阶段研究的问题是：在带宽与能耗受限、存在丢包和误码的可穿戴链路上，
如何用低开销协议及时、完整、可验证地传输生理遥测数据。

## 已实现

- GTP/1.0：8 字节头、0–200 字节载荷、2 字节 CRC-16/MODBUS。
- 心率与电量统一经过 GTP 编码、信道、校验和解码后再进入 HUD。
- 固定随机种子的模拟心率，实验可重复。
- 丢包、单字节误码和逻辑抖动注入。
- 增量节流：变化达到阈值立即发送，静默期定时兜底。
- 五组对照实验自动输出 CSV、JSON 和 PNG。
- 无摄像头 HUD 自检，可生成汇报截图。
- 标准 BLE 心率服务接口 `0x180D/0x2A37` 与电量接口
  `0x180F/0x2A19`。

## 诚实边界

当前没有可用于测试的华为 GT5 或标准 BLE 心率设备。因此：

- 所有量化结果均为固定种子的模拟信道实验；
- 不声称 GT5 真机已经接入；
- BLE 代码只证明接口与协议路径已经实现，真机兼容性留待后续验证；
- 本阶段不包含认证、加密、重传或真实能耗测量。

## 快速运行

在项目根目录执行：

```powershell
python -m pip install -r requirements.txt

# 协议、遥测桥、信道和 HUD 自检
python -m unittest discover -s versions\v1.1_watch -p "test_*.py" -v

# 生成正式实验结果
python versions\v1.1_watch\run_stage2_experiment.py `
  --output docs\stage2_results --seed 20260923 --samples 300

# 生成正式 HUD 截图（不下载 YOLO，不需要摄像头）
python versions\v1.1_watch\hr_hud_full.py `
  --source none --hr-source sim --seed 20260923 --selftest `
  --selftest-output docs\stage2_results\stage2_hud_preview.png
```

## 五组实验

| 场景 | 节流 | 丢包 | 误码 | 抖动 |
|---|---|---:|---:|---:|
| `full_stream` | 关闭 | 0% | 0% | 0 ms |
| `delta_throttle` | 开启 | 0% | 0% | 0 ms |
| `packet_loss` | 开启 | 10% | 0% | 5–30 ms |
| `bit_errors` | 开启 | 0% | 5% | 5–30 ms |
| `mixed_degradation` | 开启 | 10% | 5% | 5–50 ms |

结果目录包含：

- `stage2_experiment_records.csv`：逐样本记录；
- `stage2_experiment_summary.json`：汇报和报告的唯一量化数据源；
- `stage2_experiment_results.png`：实验图表；
- `stage2_hud_preview.png`：AR HUD 成果截图。

## 文件说明

| 文件 | 作用 |
|---|---|
| `gtp.py` | 帧编解码、CRC 和增量节流 |
| `telemetry.py` | GTP 桥、模拟源和 BLE 源 |
| `experiment.py` | 劣化信道、实验运行与制品输出 |
| `run_stage2_experiment.py` | 五组正式实验命令行入口 |
| `hr_hud_full.py` | 心率、检测、GLM 与 HUD 融合窗口 |
| `test_gtp.py` | 原有协议测试 |
| `test_telemetry.py` | 遥测桥与数据源测试 |
| `test_experiment.py` | 信道、指标和制品测试 |
| `test_hud_selftest.py` | 无硬件 HUD 端到端测试 |
