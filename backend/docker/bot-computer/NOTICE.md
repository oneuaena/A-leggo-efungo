# Bot desktop runtime notices

The runtime image is assembled from separately maintained third-party
components. This repository does not copy their implementation source files.

- `ghcr.io/trycua/linux:24.04` is pinned by the multi-architecture manifest
  digest in `Dockerfile`. It provides the Ubuntu 24.04 XFCE/Xvfb desktop,
  Chromium, accessibility support, and `cua-spacesd`. Upstream source and
  component notices: <https://github.com/trycua/cua/tree/main/libs/images>.
- CUA Driver 0.58.1 is installed from architecture-specific Python wheels
  whose URLs and SHA-256 hashes are pinned in `Dockerfile`. The wheel declares
  the MIT License. Upstream: <https://github.com/trycua/cua/tree/main/libs/cua-driver>.
- Ubuntu packages retain their upstream licenses and notices in the container
  image. The image includes XFCE, Chromium, Xvfb, supervisor and their runtime
  dependencies from Ubuntu 24.04 repositories.
- OpenMausBot and Rakazo were reviewed as architectural references only. No
  source implementation was copied; their licenses do not apply to this code.

The `cua-driver` wheel's MIT notice is reproduced below.

MIT License

Copyright (c) 2025 Cua AI, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
