# v0.45.1 detector check

**Measured on December 20, 2026 (UTC), on macOS and Linux.** The published v0.45.1 browse release was checked against the [detector release bar](detector-release-bar.md), back to back with the previous release, v0.45.0-1, on the same machine, network and Chrome build. The method, target definitions and privacy rules are those of the [v0.43.0 report](verification-0.43.0.md).

## Builds compared

| Build | Source | Native SHA-256 |
| --- | --- | --- |
| v0.45.0-1 baseline | Published, installed v0.45.0-1 release | `d26c73404466d2bf117e9ce2b91a65b6d75e94322ea85cf8f146738c1862a578` |
| v0.45.1 candidate | Published v0.45.1 `darwin-arm64` archive, checked against its `SHA256SUMS`. Upstream [v0.45.1](https://github.com/vercel-labs/agent-browser/releases/tag/v0.45.1) (`d0f06133e8e30f699c6ac7d435e4dd04c899beea`), patched by `scripts/patch_upstream.py` at `77a3540` | `0c21ab034357b404eaad6974c4a389e1d492a9d9dd8fa3424d951d88dd8e28bc` |

Environment: macOS ARM64, Google Chrome **159.0.8154.110** for every capture in both runs. The archive records patch script SHA-256 `7446d78e206a5c92f0e3678cf87f5962f29a1ce38847ace1cf90b920fa0f60d2`, which matches `77a3540`.

Before release, the Linux build of v0.45.1 passed the Python regressions, all 3,891 upstream Rust unit tests and the loopback smoke suite on a boatparty sandbox, and PR CI passed the same steps on macOS and Linux.

## Results

Both runs used `--targets all --exercise-rebrowser --verify-turnstile`, captured 13 targets, skipped G2 and ShieldSquare explicitly, and exited 0. Every session closed. `compare_detectors.py` reported that both runs meet every check of the bar.

| Target | v0.45.0-1 on Chrome 159 | v0.45.1 on Chrome 159 |
| --- | --- | --- |
| SannySoft | 0 failed cells | Same |
| Rebrowser, before deliberate calls | 0 red, 0 yellow | Same |
| Rebrowser, after deliberate calls | 0 red, 0 yellow | Same |
| DeviceAndBrowserInfo | `isBot: false`; 0 true signals | Same |
| ScrapingCourse Cloudflare demo | Challenge-success content reached | Same |
| Fingerprint | `bot: not_detected`, `tampering: false`, `anti_detect_browser: false`, `suspect_score: 0` | Same |
| BrowserScan | **Normal** | **Normal** |
| incolumitas | Only FAIL: legacy `WEBDRIVER` | Same |
| reCAPTCHA v3 demo | `success: true`, score `0.9` | Same |
| Managed Turnstile demo | Server `success: true` after one ordinary Verify click | Same |
| Non-interactive Turnstile demo | Server `success: true` after one ordinary Verify click | Same |
| TLS endpoint | HTTP/2; JA4 `t13d1517h2_8daaf6152771_cb7bf5808d99`; HTTP/2 hash `52d84b11737d980aef856699f885ca86` | Identical |
| Browser properties | `navigator.webdriver` false; Chrome 159 UA without `HeadlessChrome`; 1920×1080 screen | Same |
| Client hints | `fullVersionList` reports `159.0.8154.110` | Same |

This is the first run of the current bar on Chrome 159. The v0.45.0-1 baseline reproduced its Chrome 158 results, so the bar carries over to Chrome 159.

## Notes on upstream v0.45.1

- Frame scope now covers every CDP engine. The patch keeps the isolated-world `eval` for Chrome only; Lightpanda and Obscura keep upstream evaluation.
- `launch_chrome` has a startup deadline. The Linux `--version` probe behind the headless user agent is now bounded at 5 seconds, so an executable that hangs on it cannot use up the launch budget.
- The process-group guard extends to upstream's new kill paths: `kill_and_wait`, the shared helper used by Lightpanda, Obscura and WebDriver, and Firefox's tree kill.
- No new `Runtime.enable` calls: the same four initialization sites are patched as in v0.45.0.

## Linux

**Measured on December 20, 2026 (UTC)** on an Ubuntu 26.04.1 x86_64 host with Google Chrome **158.0.8127.107**, back to back with the same harness flags. The v0.45.0-1 baseline was the installed release. The v0.45.1 candidate was the published `linux-x86_64` archive, checked against `SHA256SUMS`, which records the same patch script SHA-256 and upstream commit as the macOS archive.

| Build | Native SHA-256 |
| --- | --- |
| v0.45.0-1 baseline | `501f8e960cdd0b8700e858e6b1b32aa7ba8c9c6cc33b265b4a44c889471ea78f` |
| v0.45.1 candidate | `2d364584fd8d87e5e78a24c454f1c3cac572fafff91a58b75b2548cf89b861d5` |

Both runs captured 13 targets, skipped G2 and ShieldSquare, exited 0 and closed every session. Both met every check of the bar, with identical results:

- The macOS results above, apart from the two accepted Linux software-rendering differences: one failed SannySoft cell (WebGL renderer, `SwiftShader`) and Rebrowser's `headless` yellow, before and after the deliberate calls.
- Rebrowser's `useragent` check is green on Linux. This is the first Linux measurement with the client-hint fix, and it confirms the fix there, so the bar no longer tolerates that yellow.
- Client hints report `158.0.8127.107`, the running Chrome's version. TLS matched macOS: JA4 `t13d1517h2_8daaf6152771_cb7bf5808d99` and the same HTTP/2 hash.

The Linux evidence is kept privately on the measuring host under `dist/evidence/linux-baseline-0-45-0-1-20261220T140207Z-28d87c/` and `dist/evidence/linux-candidate-0-45-1-20261220T140552Z-16a74c/`.

## Reproduce

```bash
python3 scripts/check_detectors.py --binary <v0.45.0-1 native> --targets all \
  --exercise-rebrowser --verify-turnstile --label baseline-0.45.0-1
python3 scripts/check_detectors.py --binary <v0.45.1 native> --targets all \
  --exercise-rebrowser --verify-turnstile --label candidate-0.45.1
python3 scripts/compare_detectors.py dist/evidence/<baseline> dist/evidence/<candidate>
```

The harness writes labels with dashes (`baseline-0-45-0-1-…`). The raw evidence is kept privately under the ignored `dist/evidence/baseline-0-45-0-1-20261220T124717Z-1c56b6/` and `dist/evidence/candidate-0-45-1-20261220T125109Z-77c181/`.
