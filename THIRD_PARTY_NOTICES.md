# Third-party notices

SubNyx is MIT-licensed software. It can install, call, or interoperate
with independent third-party software and services. Those projects keep their
own licenses, trademarks, privacy terms, and service terms.

## Optional GUI language assistance dependencies

- Spylls 0.1.7 (MPL-2.0), https://github.com/zverok/spylls — installed through
  the GUI extra, not vendored. Its bundled en_US dictionary retains upstream
  dictionary notices. Additional user-selected Hunspell dictionaries keep their
  own licenses; SubNyx does not redistribute or automatically download them.
- Snowballstemmer 3.1.1 (BSD-3-Clause), https://github.com/snowballstem/snowball —
  installed through the GUI extra, not vendored. Word-form matches are suggestions,
  not linguistic certification or automatic replacements.

These pure-Python dependencies do not require a host Hunspell executable.

## Material distributed in this repository

### Lucide icons

The SVG navigation icons in
`nyx_ai_translator/gui/static/icons/` are from `lucide-static` 1.27.0.

- Project: <https://github.com/lucide-icons/lucide>
- License: ISC; some icons derived from Feather are also covered by MIT
- Copyright: Lucide Icons and Contributors; Feather portions copyright
  2013-present Cole Bemis

Each distributed SVG retains its `@license` marker. The upstream license is:

> ISC License
>
> Copyright (c) 2026 Lucide Icons and Contributors
>
> Permission to use, copy, modify, and/or distribute this software for any
> purpose with or without fee is hereby granted, provided that the above
> copyright notice and this permission notice appear in all copies.
>
> THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
> WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
> MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY
> SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
> WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION
> OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF OR IN
> CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.

The Feather-derived portions are available under the MIT License shown in the
upstream Lucide license file: <https://github.com/lucide-icons/lucide/blob/main/LICENSE>.

### SubNyx logo and project artwork

`assets/logo.png` is based on the original Nyx artwork supplied by the project owner. The remaining SubNyx
workflow diagrams and screenshots are project-created documentation assets.
The MIT software license does not grant permission to imply endorsement or use
the Nyx or SubNyx name or logo as the identity of a different product.

### JASSUB and packaged fonts

Playback Review distributes pinned JASSUB 1.8.8 and its libass/WebAssembly
worker under the MIT License. Source and project information:
<https://github.com/ThaUnknown/jassub>. The complete upstream copyright and
license text are preserved at
`nyx_ai_translator/gui/static/vendor/jassub/COPYRIGHT` and
`LICENSE-JASSUB`.

The bundled Noto Sans Arabic font is distributed under the SIL Open Font
License 1.1. Its notice is preserved beside the font as
`LICENSE-NOTO-SANS-ARABIC`. Liberation Sans data included by JASSUB retains its
upstream notice in the same directory. These local assets avoid a runtime CDN,
remote font request, Node.js, or Docker dependency.

### Pure-Python PGS implementation

SubNyx contains its own PGS parser and renderer. Its behavior was independently
cross-checked against Suptext and PGSRip during development; SubNyx does not copy,
import, or redistribute either project.

## Optional software downloaded or used separately

The following programs are not embedded in the Python wheel or source
distribution. The Windows Full installer downloads pinned archives directly
from the stated upstream sources after displaying the installation workflow;
Linux and macOS users obtain them from their normal package managers.

| Component | SubNyx use | License / source |
|---|---|---|
| Python | Isolated Windows runtime | PSF License: <https://www.python.org/about/legal/> |
| FFmpeg / FFprobe | Media probing and subtitle extraction | The pinned Gyan essentials build is GPLv3; source and build details: <https://www.gyan.dev/ffmpeg/builds/> |
| MKVToolNix | Preferred Matroska track extraction | GPLv2: <https://mkvtoolnix.download/doc/README.md> |
| Tesseract OCR | Image-subtitle recognition | Apache-2.0: <https://github.com/tesseract-ocr/tesseract> |
| tessdata_best models | OCR language data | Apache-2.0: <https://github.com/tesseract-ocr/tessdata_best> |
| 7-Zip | Temporary Windows extraction helper | LGPL-2.1-or-later with documented BSD and unRAR portions: <https://www.7-zip.org/license.txt> |

Downloaded archives retain their upstream notices where supplied. SubNyx records
the pinned version, source URL, size, and checksum in its installer/component
manifests. SubNyx does not modify those third-party binaries.

## Optional local-provider stack

The Docker files start independent services and models; they are not linked
into SubNyx and are removed separately by Docker.

| Component | License / source |
|---|---|
| Ollama | MIT: <https://github.com/ollama/ollama> |
| LibreTranslate | AGPL-3.0: <https://github.com/LibreTranslate/LibreTranslate> |
| Argos Translate | MIT or CC0: <https://github.com/argosopentech/argos-translate> |
| Qwen model selected by the example stack | Model-specific license displayed by Ollama; users must review it before use |

## Python dependencies

Python dependencies are declared in `pyproject.toml` and pinned for
certification in `constraints/release.txt`. Release candidates include a
CycloneDX SBOM with exact resolved versions. Dependency licenses remain those
published in each package's wheel metadata and source distribution; installing
SubNyx does not relicense those packages under MIT.

The principal runtime dependencies use permissive or weak-copyleft licenses,
including certifi (MPL-2.0), defusedxml (PSFL), keyring (MIT), Lingua
(Apache-2.0), FastAPI (MIT), Uvicorn (BSD-3-Clause), Pillow (MIT-CMU), and the
Model Context Protocol Python SDK (MIT). The optional Argos dependency and its
models have their own dependency/model notices.

## Hosted translation providers

OpenRouter, OpenAI, Gemini, DeepL, Azure Translator, Google Cloud Translation,
Google Translate, MyMemory, and public LibreTranslate servers are external
services. Their API/service terms, privacy policies, quotas, and model licenses
apply independently. SubNyx does not grant rights to those services or models.

## Beacon tutorial

The Beacon animation, dialogue and subtitle examples are original SubNyx documentation materials distributed with the project under its MIT license. They illustrate editing and subtitle layout. They contain no footage from a film or series. The rendered examples use system fonts without distributing the font files.

## Anime examples in the English and Arabic READMEs

The stills and brief dialogue excerpts from *Detective Conan* and *Let This Grieving Soul Retire!* illustrate how SubNyx handles subtitle positioning, timing, context and editing. The original artwork, footage and dialogue belong to their respective rights holders. The SubNyx MIT license does not cover that third-party material. No episode video or commercial subtitle file is included.

تُستخدم اللقطات والمقتطفات القصيرة من الحوار في الدليلين العربي والإنجليزي لتوضيح مواضع الترجمة وتوقيتها وسياقها وطريقة تعديلها. تظل حقوق هذه المواد لأصحابها ولا يشملها ترخيص MIT الخاص ببرنامج SubNyx. لا تتضمن الحزمة فيديو لأي حلقة أو ملف ترجمة تجاريًا.
