# ShortForge desktop components

The bundled runtime uses Fedora Python and contains the wheel metadata and license notices for each pinned Python dependency. The frontend license files accompany the built dashboard. React, React DOM, Scheduler and Lucide notices are included here.

Concat 0.2.8 is distributed as an unmodified native editor under AGPL-3.0-or-later. The Concat license and upstream third-party notices are included here. Its exact source revision, build scripts and dependency lock are in the accompanying source archive. [Concat source](https://github.com/jub0t/Concat/tree/1d04d1472a3f986fe1ed592e618c25b687f0dbfb)

The FFmpeg and ffprobe executables come from the FFmpeg-Builds Linux GPL release. The upstream binary's license is included here. The accompanying source archive contains the FFmpeg source revision and its build recipes. [FFmpeg source](https://github.com/FFmpeg/FFmpeg/tree/945159fc5b) · [Build recipes](https://github.com/FFmpeg-Builds/FFmpeg-Builds/tree/c749f2e6531ef8ff4b83c5babe7af739d5243aa6)

Concat links a separate September build of FFmpeg. Its source and build recipes are included alongside the November standalone command-line tools. The dependency checkout revisions are pinned by the respective build recipes and Concat's Cargo and CI locks. [Linked FFmpeg source](https://github.com/FFmpeg/FFmpeg/tree/29e619e767) · [Linked FFmpeg build recipes](https://github.com/FFmpeg-Builds/FFmpeg-Builds/tree/6c9aec5fc9a72ec3abedd1fa84db141fa18cf52b)

The source archive also contains the x264, x265 and libvpx inputs for the two Linux builds. Its inventory identifies the crate archives and source caches to mirror. The binary includes additional third-party code. The publisher must retain the matching dependency sources, reconcile native build inputs and publish source access alongside each binary release. The source-mirror procedure is in the release build instructions.
