# Third-party notices

## Living-ASCII

This project adapts algorithmic ideas from `living-ascii` by Yusen for its
video-only glyph analysis and colour reconstruction. The Python code here was
implemented for this project and does not copy upstream JavaScript or GLSL.

- Upstream: https://github.com/yusen-dev/living-ascii
- Reference revision: `510bd644e88d37a40a0143e8c926ad989f60da32`
- Relevant ideas: multi-scale structure tensors and doubled-angle orientation
  maps (`src/maps.js`), orientation-conditioned stroke glyphs, coverage-aware
  cell colour solving (`src/ascii.js`), and reduction of direction/coherence.
- Copyright: Copyright (c) 2026 Yusen
- License: MIT (full text follows)

MIT License

Copyright (c) 2026 Yusen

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
