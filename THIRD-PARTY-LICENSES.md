# Third-party software in Statspad

Statspad is licensed under the GNU Affero General Public License v3.0 or later (see `LICENSE`).

The Windows build of Statspad includes the open-source software listed below. Each component stays under its own license. The full license texts and notices ship with the app in `THIRD-PARTY-LICENSES-FULL.txt` (in the `server` folder, generated at every build from what the build contains) and `NOTICE`. All of them are compatible with AGPL-3.0-or-later.

## 1. Runtime pieces

| Component | Version | License | Notes |
|---|---|---|---|
| CPython | 3.11.15 | PSF-2.0 | Includes OpenSSL 3.5.7 (Apache-2.0), libffi (MIT), expat (MIT), mpdecimal (BSD-2-Clause), zlib (Zlib), SQLite (public domain) |
| Microsoft Visual C++ runtime (vcruntime140, msvcp140) | — | Microsoft Visual Studio redistributable terms | Shipped unmodified with the server; the desktop app links it statically |
| PyInstaller bootloader | 6.22.3 | GPL-2.0-or-later with the PyInstaller bootloader exception | The exception allows bundling apps under any license |
| NSIS installer stub | — | Zlib (with bzip2/zlib parts) | Windows installer only |
| Microsoft Edge WebView2 Runtime | system | Microsoft software license | **Not bundled**: Statspad uses the copy already on Windows |
| Microsoft WebView2 SDK loader (via webview2-com-sys) | — | BSD-3-Clause-style (Microsoft) | Linked into the desktop app |

## 2. Python packages (server)

| Package | Version | License |
|---|---|---|
| aiohappyeyeballs | 2.7.1 | PSF-2.0 |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT (includes llhttp, MIT) |
| aiosignal | 1.4.0 | Apache-2.0 |
| attrs | 26.1.0 | MIT |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.1 | BSD-3-Clause |
| comtypes | 1.5.0 | MIT |
| frozenlist | 1.8.0 | Apache-2.0 |
| hidapi | 0.15.0 | BSD-3-Clause (chosen from BSD / GPL-3.0 / HIDAPI original) |
| icalendar | 7.3.2 | BSD-2-Clause |
| idna | 3.21 | BSD-3-Clause |
| ifaddr | 0.2.0 | MIT |
| importlib_metadata | 10.2.0 | Apache-2.0 |
| jaraco.classes / jaraco.context / jaraco.functools | 3.4.0 / 6.1.2 / 4.6.0 | MIT |
| keyring | 25.7.0 | MIT |
| lazy-importer | 0.1.0 | Apache-2.0 |
| more-itertools | 11.2.1 | MIT |
| multidict | 7.2.1 | Apache-2.0 |
| numpy | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 (includes OpenBLAS, BSD-3-Clause) |
| nvidia-ml-py (pynvml) | 13.615.71 | BSD-3-Clause |
| onnxruntime | 1.32.0 | MIT (see its ThirdPartyNotices in the full text) |
| pillow | 13.0.0 | MIT-CMU (includes libjpeg-turbo, libpng, zlib, libtiff, libwebp, libavif, lcms2, FreeType) |
| piper-tts | 1.9.0 | GPL-3.0-or-later (includes espeak-ng data, GPL-3.0-or-later) |
| piper voice data: Lithuanian | — | CC-BY-4.0 |
| piper voice data: Hebrew, g2pW | — | MIT / Apache-2.0 |
| propcache | 0.5.4 | Apache-2.0 (NOTICE) |
| psutil | 7.2.2 | BSD-3-Clause |
| pycaw | 20260927 | MIT |
| pycparser | 3.12 | BSD-3-Clause |
| python-dateutil | 2.9.0.post0 | Apache-2.0 OR BSD-3-Clause |
| pywin32-ctypes | 0.2.3 | BSD-3-Clause |
| recurring-ical-events | 3.8.2 | LGPL-3.0-or-later |
| segno | 1.6.6 | BSD-3-Clause |
| six | 1.17.0 | MIT |
| sounddevice | 0.5.6 | MIT (includes PortAudio, MIT) |
| typing_extensions | 4.16.0 | PSF-2.0 |
| tzdata | 2026.6 | Apache-2.0 (IANA tz data: public domain) |
| winrt-runtime and winrt-Windows.* | 4.2.1 / 10.0.28000.2957 | MIT |
| x-wr-timezone | 2.0.1 | LGPL-3.0-or-later |
| yarl | 1.25.1 | Apache-2.0 (NOTICE) |
| zeroconf | 0.154.0 | LGPL-2.1-or-later |
| zipp | 4.1.2 | MIT |

The LGPL libraries (zeroconf, recurring-ical-events, x-wr-timezone) are included unmodified as separate Python modules in the app folder, and their source is available from PyPI and from the Statspad source.

Installed but **not** shipped in the Windows build: pyinstaller, pyinstaller-hooks-contrib, altgraph, pefile, setuptools, packaging, pyflakes, backports.tarfile (build and dev tools), and protobuf, flatbuffers (onnxruntime dependencies that PyInstaller did not collect).

## 3. Rust crates (desktop app)

Crates linked into `statspad-app` for x86_64-pc-windows-msvc (normal dependencies, proc-macros and build-only crates excluded): **245**.

| License (as declared in Cargo.toml) | Crates | Count |
|---|---|---|
| MIT OR Apache-2.0 | anyhow 1.0.105, base64 0.23.1, bitflags 2.13.2, bs58 0.5.1, camino 1.2.6, cargo-platform 0.3.3, cfg-if 1.0.5, chrono 0.4.45, chunked_transfer 1.5.0, cookie 0.18.3, crc32fast 1.5.6, crossbeam-channel 0.5.17, crossbeam-utils 0.8.23, deranged 0.5.9, dirs 7.0.0, dirs-sys 0.5.0, dtoa 1.0.11, dyn-clone 1.0.20, erased-serde 0.4.11, fdeflate 0.3.7, flate2 1.1.11, form_urlencoded 1.2.3, futures-channel 0.3.34, futures-core 0.3.34, futures-io 0.3.34, futures-sink 0.3.34, futures-task 0.3.34, futures-util 0.3.34, getrandom 0.2.17, getrandom 0.3.4, getrandom 0.4.4, glob 0.3.4, hashbrown 0.12.3, hashbrown 0.17.2, heck 0.5.0, hex 0.4.3, html5ever 0.40.1, http 1.6.0, httparse 1.10.1, httpdate 1.0.3, idna 1.1.0, image 0.25.10, ipnet 2.12.3, itoa 1.0.19, json-patch 5.0.0, jsonptr 0.8.2, keyboard-types 0.8.3, libc 0.2.191, lock_api 0.4.14, log 0.4.35, markup5ever 0.40.0, mime 0.3.18, num-conv 0.2.2, num-traits 0.2.19, once_cell 1.21.4, parking_lot 0.12.5, parking_lot_core 0.9.12, percent-encoding 2.3.2, png 0.18.1, powerfmt 0.2.1, proc-macro2 1.0.107, quote 1.0.47, ref-cast 1.0.27, regex 1.13.2, regex-automata 0.4.19, regex-syntax 0.8.12, reqwest 0.13.5, rustls-pki-types 1.16.0, rustls-platform-verifier 0.7.1, scopeguard 1.2.0, semver 1.0.28, serde 1.0.229, serde-untagged 0.1.9, serde_core 1.0.229, serde_json 1.0.157, serde_spanned 1.1.3, serde_with 3.25.0, serialize-to-javascript 0.1.2, servo_arc 0.5.0, siphasher 1.0.4, smallvec 1.16.6, socket2 0.6.5, softbuffer 0.4.8, stable_deref_trait 1.2.1, string_cache 0.11.0, tempfile 3.27.0, tendril 0.5.1, thiserror 2.0.21, time 0.3.55, time-core 0.1.9, tiny_http 0.12.0, tokio-rustls 0.26.6, toml 1.2.3+spec-1.1.0, toml_datetime 1.1.3+spec-1.1.0, toml_parser 1.1.7+spec-1.1.0, toml_writer 1.2.0+spec-1.1.0, tray-icon 0.27.0, typed-path 0.13.0, typeid 1.0.3, unicode-segmentation 1.13.3, url 2.5.9, web-time 1.1.0, web_atoms 0.3.0, windows 0.62.2, windows-collections 0.3.2, windows-core 0.62.2, windows-future 0.3.2, windows-link 0.101.0, windows-link 0.2.1, windows-numerics 0.3.1, windows-registry 0.6.1, windows-result 0.4.1, windows-strings 0.5.1, windows-sys 0.101.0, windows-sys 0.59.0, windows-sys 0.61.2, windows-targets 0.52.6, windows-threading 0.2.1, windows-version 0.1.7, windows_x86_64_msvc 0.52.6 | 120 |
| MIT | auto-launch 0.6.1, bytes 1.12.2, cargo_metadata 0.23.1, cfb 0.14.0, derive_more 2.1.1, dom_query 0.30.0, http-body 1.1.0, http-body-util 0.1.5, hyper 1.13.1, hyper-util 0.1.21, infer 0.22.0, minisign-verify 0.3.0, mio 1.2.5, new_debug_unreachable 1.0.6, phf 0.14.0, phf_shared 0.14.0, plist 1.10.5, precomputed-hash 0.1.1, quick-xml 0.42.0, schemars 0.8.22, schemars 0.9.0, schemars 1.2.3, simd-adler32 0.3.10, slab 0.4.12, tokio 1.54.1, tokio-util 0.7.20, tower 0.5.3, tower-http 0.6.11, tower-layer 0.3.3, tower-service 0.3.3, tracing 0.1.44, tracing-core 0.1.36, try-lock 0.2.5, urlpattern 0.6.0, want 0.3.2, webview2-com 0.39.1, webview2-com-sys 0.39.1, winnow 1.0.5, zip 9.9.0, zmij 1.0.23 | 40 |
| Apache-2.0 OR MIT | ascii 1.1.0, atomic-waker 1.1.2, bit-set 0.11.1, bit-vec 0.10.2, ctor 1.0.14, equivalent 1.0.3, fastrand 2.5.0, idna_adapter 1.2.2, indexmap 1.9.3, indexmap 2.14.2, muda 0.22.2, pin-project-lite 0.2.19, rustc-hash 2.1.4, tauri 2.13.0, tauri-plugin-single-instance 2.5.5, tauri-plugin-updater 2.14.1, tauri-runtime 2.13.0, tauri-runtime-wry 2.13.0, tauri-utils 2.11.0, utf8_iter 1.1.0, utf_types 1.0.0, uuid 1.29.3, window-vibrancy 0.8.1, wry 0.58.2, zeroize 1.9.2 | 25 |
| Unicode-3.0 | icu_collections 2.4.0, icu_locale_core 2.4.0, icu_normalizer 2.4.0, icu_normalizer_data 2.4.0, icu_properties 2.4.0, icu_properties_data 2.4.0, icu_provider 2.4.0, litemap 0.8.3, potential_utf 0.1.6, tinystr 0.8.5, writeable 0.6.4, yoke 0.8.4, zerofrom 0.1.8, zerotrie 0.2.5, zerovec 0.11.9 | 15 |
| Unlicense OR MIT | aho-corasick 1.1.5, byteorder-lite 0.1.0, jiff 0.2.46, jiff 1.1.0, jiff-core 0.1.8, jiff-core 1.1.0, jiff-tzdb 0.1.10, jiff-tzdb 1.0.0, jiff-tzdb-platform 0.1.3, jiff-tzdb-platform 1.0.0, memchr 2.8.4, same-file 1.0.6, walkdir 2.5.1, winapi-util 0.1.11 | 14 |
| MPL-2.0 | cssparser 0.38.0, dtoa-short 0.3.5, option-ext 0.2.0, selectors 0.41.0 | 4 |
| BSD-3-Clause | alloc-no-stdlib 3.0.0, alloc-stdlib 0.3.0, subtle 2.6.1 | 3 |
| Apache-2.0 | sync_wrapper 1.0.3, tao 0.38.0 | 2 |
| Apache-2.0 OR ISC OR MIT | hyper-rustls 0.27.10, rustls 0.23.48 | 2 |
| BSD-3-Clause OR Apache-2.0 | moxcms 0.8.1, pxfm 0.1.30 | 2 |
| CC0-1.0 OR MIT-0 OR Apache-2.0 | constant_time_eq 0.6.2, dunce 1.0.5 | 2 |
| ISC | rustls-webpki 0.103.17, untrusted 0.9.0 | 2 |
| MIT OR Zlib OR Apache-2.0 | miniz_oxide 0.8.9, miniz_oxide 0.9.1 | 2 |
| Zlib | foldhash 0.2.0, zlib-rs 0.6.9 | 2 |
| Zlib OR Apache-2.0 OR MIT | bytemuck 1.25.2, tinyvec 1.13.3 | 2 |
| (MIT OR Apache-2.0) AND Unicode-3.0 | unicode-ident 1.0.27 | 1 |
| 0BSD OR MIT OR Apache-2.0 | adler2 2.0.1 | 1 |
| Apache-2.0 OR MIT | fnv 1.0.7 | 1 |
| Apache-2.0 AND ISC | ring 0.17.14 (BoringSSL parts: Apache-2.0) | 1 |
| Apache-2.0 AND MIT | dpi 0.1.2 | 1 |
| BSD-3-Clause AND MIT | brotli 9.1.5 | 1 |
| BSD-3-Clause OR MIT | brotli-decompressor 6.4.2 | 1 |
| MIT OR Apache-2.0 OR Zlib | raw-window-handle 0.6.2 | 1 |

The MPL-2.0 crates are used unmodified; their source is available from crates.io.

## 4. Fonts and icons

- Statspad bundles no font files. It uses the fonts already on the device (Segoe UI, system UI fonts, Cascadia Mono, Consolas).
- The Statspad icons and logo are original artwork of the Statspad maintainers. They are not covered by the AGPL; see the trademark note in the README.

## 5. Web pages

The dashboard and setup pages (`web/`) use no third-party JavaScript or CSS libraries.
