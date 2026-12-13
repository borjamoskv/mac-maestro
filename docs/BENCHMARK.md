# Native measurements for 0.3.0

## Paired comparison

Two installed stdio servers took turns on the same nonactivating macOS panel. Both used Python 3.14.0, MCP 1.30.0, PyObjC 13.1 and jsonschema 4.26.0. The comparison used [`167b159`](https://github.com/borjamoskv/mac-maestro/commit/167b1590239178109d357790f0872a3858a33497) as the baseline and the package sources at [`cbb9657`](https://github.com/borjamoskv/mac-maestro/commit/cbb96571b8193f891e05992b29c1942c7fba9968) for the current build. Both source fingerprints are in the [paired samples](benchmark-0.3.0-paired.json).

The window had 101 AX nodes, including 96 extra static labels. Each request selected the Increment button and verified one change to the same counter. The initial counter was 0 and the final independent snapshot showed 42. Every requested transition was verified. The foreground application and window matched at each check and the panel was removed.

| Time in milliseconds | Baseline p50 | Current p50 | Baseline p95 | Current p95 |
| --- | ---: | ---: | ---: | ---: |
| Semantic click with verification | 417.23 | 341.69 | 581.43 | 451.14 |
| Post-click observation | 73.60 | 47.31 | 113.37 | 97.24 |

After one warm-up pair, the two servers alternated which went first for 20 paired rounds. The current build completed the click faster in 18 rounds. Its p50 fell by **18.1%** for the full click and **35.7%** for the observation alone. The total includes transport, an initial action snapshot, the press, focus checks and verification. Percentiles use nearest ranks 10 and 19. These measurements describe this window and machine under concurrent load. A smaller window may benefit less because each read also checks the process and window again.

A separate [regression test](../tests/test_verification.py) counts target attributes in a simulated 100-node tree with 96 unrelated text fields. One post-click observation went from 901 attribute reads to 211, including a reduction from 100 AXValue reads to one. The observer made zero action-list or write-capability requests. This count excludes foreground checks and the initial action snapshot. The simulated fields and the native labels have different AX roles.

To reproduce the paired run, install both builds with the macOS extra in separate environments. Run the new script in the current environment and point it at the trusted baseline executable. Both servers need Accessibility permission and support for `verify`. The two builds must have different source fingerprints.

```sh
MAC_MAESTRO_NATIVE_TESTS=1 python -I tests/benchmark_native.py \
  --compare-with /path/to/baseline/bin/mac-maestro-mcp
```

## Small-panel follow-up

The [intermediate build](benchmark-0.3.0-intermediate.json) completed 21 rounds with the original small panel after the observer changes and before the final typing and fixture changes. All 42 transitions were verified. Its warm p50 was 275.88 ms for a semantic click and 546.70 ms for a visual click. Compared with the original run below, the semantic p50 increased by about 14 ms while the visual p50 decreased by about 7 ms. The two small-panel runs were performed at different times under different loads.

On the build used for the paired comparison, both native self-tests passed separately. A subsequent repeat of the small-panel benchmark stopped when the foreground check before a `get_ui_snapshot` call reported `focus_changed`. The fixture was removed. The trigger for the focus change is unknown. That interrupted attempt produced no timing series and is excluded from all percentiles. The paired comparison above measures semantic clicks only.

## Original small-panel reference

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
