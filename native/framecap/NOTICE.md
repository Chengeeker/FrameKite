# FrameCap attribution

`native/framecap/FrameCap.cpp` is derived from the MIT-licensed stub in
[34736384/genshin-fps-unlock](https://github.com/34736384/genshin-fps-unlock),
which is released under the MIT License:

```
MIT License

Copyright (c) 2021-Present 34736384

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
```

## What FrameKite changed

- Dropped the Zydis dependency (about 11 MB of vendored source). Only the
  frame-limit write is kept; the mobile-UI hook that upstream also performs is
  not included, because it is unrelated to frame rate.
- Added bounds checks around every derived address so a mismatched game build
  fails with a status instead of reading or writing outside the il2cpp section.
- Replaced the in-game message boxes with a shared-memory status block, so the
  panel reports the exact outcome without interrupting the game.
- Pinned the module from the worker thread instead of leaving an unpinned DLL
  with a running thread during process shutdown.

The upstream README states that modifying game memory with an unauthorized
third-party application violates the game's terms of service. FrameKite keeps
the feature off by default, behind an advanced page that has to be enabled
explicitly, and asks for confirmation before it turns on.
