# Round 1 baseline evaluation

Evidence: deterministic simulation, not outdoor measurements.

## Extracted repository parameters

| Parameter | Actual value |
|---|---|
| Video header | 20 B, `!2sIHHHQ` |
| Default payload L | 59980 B |
| 50,000 B JPEG native application N | 1 |
| Configured FPS | 15 |
| Explicit 1,400 B comparison: L / N | 1380 B / 37 |
| Assumed MTU 1,500 B: native IPv4 N | 34 |
| GTP HR / BATT | 11 B / 11 B |
| HR frequency | sample 1 Hz; delta >=2 bpm; max silence 5 s |
| HR transport | local bridge by default; BLE device-dependent notifications |

## 1A: empirical FLR vs theory

All scenarios use 1,000 frames per point. Loss unit is UDP for app scenarios, IPv4 fragment for native IPv4 model.

| p | Native app N=1 T / M | IPv4 N=34 T / M | MTU-safe app N=37 T / M | N=37 FPS @20 |
|---:|---:|---:|---:|---:|
| 0.0% | 0.00% / 0.00% | 0.00% / 0.00% | 0.00% / 0.00% | 20.00 |
| 0.5% | 0.50% / 0.30% | 15.67% / 16.60% | 16.93% / 16.40% | 16.72 |
| 1.0% | 1.00% / 1.20% | 28.94% / 30.00% | 31.06% / 32.60% | 13.48 |
| 1.5% | 1.50% / 1.40% | 40.18% / 40.50% | 42.83% / 43.60% | 11.28 |
| 2.0% | 2.00% / 1.40% | 49.69% / 51.30% | 52.65% / 54.50% | 9.10 |
| 3.0% | 3.00% / 3.80% | 64.50% / 63.90% | 67.60% / 69.70% | 6.06 |
| 5.0% | 5.00% / 5.00% | 82.52% / 82.70% | 85.01% / 84.50% | 3.10 |
| 8.0% | 8.00% / 8.40% | 94.13% / 95.10% | 95.43% / 94.30% | 1.14 |
| 10.0% | 10.00% / 10.30% | 97.22% / 97.70% | 97.97% / 98.10% | 0.38 |

## 1B: shared FIFO discrete-event measurements

| Scenario | Peak kB | Mean ms | P50 ms | P95 ms | P99 ms | Max ms | SD jitter ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| mtu_safe_20fps_64B_1000Hz | 51.840 | 18.502 | 18.214 | 39.096 | 40.949 | 41.378 | 12.975 |
| native_ipv4_20fps_64B_1000Hz | 50.772 | 17.747 | 17.359 | 38.242 | 40.094 | 40.524 | 12.836 |
| native_ipv4_configured_fps_64B_1000Hz | 50.761 | 13.314 | 9.679 | 37.445 | 39.940 | 40.524 | 13.516 |

## Interpretation and limits

- 50 KB means 50,000 bytes here. 50 KiB = 51,200 bytes gives 38 comparison fragments, not 37.
- Native application loss alone does NOT amplify N=37: native N=1. The MTU-safe N=37 setting is explicit and does not modify production defaults.
- Native IPv4 fragmentation is an assumption (MTU=1500, 20 B IPv4 header, DF=0); not a measured path MTU or packet capture. DF/PMTU rejection is not simulated.
- N=37 theory at p=2% is 52.65%; native modeled N=34 theory is 49.69%, not over 50%.
- Production receiver waits for ALL chunks before JPEG decoding. Partial JPEG decoder tolerance does not bypass this gate.
- FIFO is a constructed shared bottleneck, not an explicit queue in relay_server.py. Current HR default is local, not multiplexed on the video socket.
- Stress profile is 20 fps, 64 B HR/control payload at 1000 Hz (random phase each video period); these are NOT production HR defaults.
- Queue workload includes bytes in service; kB is decimal. Queue is infinite, initially empty, work-conserving and nonpreemptive. No queue overflow, Wi-Fi MAC, retries, or capture/encode CPU delays.
- 5 ms propagation is applied AFTER serialization; queue delay excludes it. Jitter = population SD of queue delays; mean absolute successive difference is also in JSON.
- Average load below link capacity can coexist with 30-40 ms burst-induced control delay; this is burst blocking, not demonstrated persistent overload.
- Uniform-phase video-only approximation: T_b=B*8/C, E[W]=T_b^2/(2*T), P(W>w)=(T_b-w)/T for 0<=w<T_b. HR traffic changes this slightly.
- Error bars are 95% Wilson intervals. 1000 trials have sampling uncertainty; do not claim exact identity with theory.
- No physical wireless, camera, BLE, cloud API, or live kernel queue measurement was performed.

References: [RFC 791](https://www.rfc-editor.org/rfc/rfc791), [RFC 8085 section 3.2](https://www.rfc-editor.org/rfc/rfc8085#section-3.2).

## Reproduce

```powershell
python experiments/round1_baseline_eval.py
```

Machine-readable summary: `round1_summary.json`; per-frame and per-HR records: CSV; lossless sample: `round1_sample_50000B.jpg`.
