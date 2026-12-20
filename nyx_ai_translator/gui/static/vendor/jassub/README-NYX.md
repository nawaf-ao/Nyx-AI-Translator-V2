# Nyx bundled ASS renderer

Nyx vendors the browser-ready files from JASSUB 1.8.8 for local, offline
subtitle review. Runtime use does not require Node.js, npm, Docker, a CDN, or a
network connection.

Upstream: <https://github.com/ThaUnknown/jassub>  
Version: 1.8.8  
npm integrity: `sha512-Vtw27Z0/hN2Tm2Qs4HAR+eONwwSD5ULo/hisPvmiaW9Ya6aFCt7esvWQSZy6nvBASbRyKmpghgeioIPqXGHA0Q==`

The newer JASSUB 2.5.14 build was evaluated first but its nested Emscripten
worker failed in the certified in-app Chromium environment. The preserved Gate
1 evidence records that failed spike. Version 1.8.8 initialized, rendered the
styled Arabic ASS fixture, and released its canvas/worker on destroy.

Remote font lookup is disabled. Nyx supplies JASSUB's Liberation Sans fallback
and the locally bundled Noto Sans Arabic variable font. Their complete license
and copyright files are in this directory.

The fixed SHA-256 values in test_phase17_playback_ui.py cover the module,
worker, both WASM builds and both font files. The preview uses no system
font lookup or MKV attachments. Missing families can be substituted during
preview. CJK coverage is limited. The saved ASS style table is unchanged.
If initialization or rendering fails, Nyx releases the worker and canvas
and displays plain text.
