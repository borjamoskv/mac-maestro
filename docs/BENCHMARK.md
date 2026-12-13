# Native measurements for 0.3.0

A local run on Apple silicon with macOS, Python 3.14 and MCP 1.30.0 exercised the installed stdio server on its own nonactivating panel. The panel was started in the background. The visual helper used a fresh build directory. This is one machine under concurrent load. The measurements describe a small counter window and should not be used as performance targets for larger applications.

Each round read one AX snapshot, captured the panel and identified Increment with Vision. It then requested a visual click and a semantic click, each with a separate AXValue precondition and expected result. The first call included Swift compilation. All 42 requested transitions were observed, starting at 0 and ending at 42. The foreground application and window matched at each check. Fixture cleanup passed.

| Operation (milliseconds) | First round | Warm p50 | Warm p95 |
| --- | ---: | ---: | ---: |
| AX snapshot | 836.84 | 25.20 | 40.83 |
| Capture and PNG encoding | 515.98 | 200.99 | 434.90 |
| OCR | 4,564.71 | 241.59 | 646.49 |
| Visual snapshot including transport and helper startup | 32,264.65 | 650.62 | 1,551.63 |
| Visual click with verification | 672.72 | 553.77 | 749.75 |
| Observation after visual click | 19.54 | 21.04 | 50.23 |
| Semantic click with verification | 254.35 | 261.94 | 323.43 |
| Observation after semantic click | 24.82 | 23.21 | 56.45 |

The 20 warm samples exclude the first round. Percentiles use nearest ranks 10 and 19 after sorting each column. Capture and OCR are measured inside the Swift helper. Observation times are included in click totals. The total for a visual click includes a fresh image comparison. Medians of the components do not add up to the median total.

During earlier native testing one separate capture failed before dispatch under load. The helper now allows up to 30 seconds for an OCR capture, keeps the 12-second refresh limit and reports a distinct timeout code. The subsequent native visual self-test observed a 0 to 1 transition. A longer deadline does not guarantee every capture will succeed.

## Reproduce

Use the [native prerequisites and setup](../CONTRIBUTING.md#opt-in-native-checks), then run the following command using the environment that contains the installed package.

```sh
MAC_MAESTRO_NATIVE_TESTS=1 python -I tests/benchmark_native.py
```

[Raw timings and source fingerprint](benchmark-0.3.0.json) contain the measured durations and checks without application titles, panel images or unrelated screen contents. Compare fingerprints before attributing these timings to another build.
