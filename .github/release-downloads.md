## Downloads

| Platform | File |
|---|---|
| macOS, Apple Silicon | `PreflopAdvisor-macos-arm64.zip` |
| macOS, Intel | `PreflopAdvisor-macos-x86_64.zip` |
| Linux x86_64 (glibc 2.35+) | `PreflopAdvisor-linux-x86_64.tar.gz` |
| Windows x86_64 | `PreflopAdvisor-windows-x86_64.zip` |

`SHA256SUMS.txt` lists the checksum of each archive.

These bundles are **not code-signed**.

- **macOS** refuses a downloaded app that is not notarized. Move
  `PreflopAdvisor.app` where you want it, then clear the quarantine flag:
  `xattr -dr com.apple.quarantine /Applications/PreflopAdvisor.app`
- **Windows** shows a SmartScreen warning: *More info* → *Run anyway*. Some
  antivirus products flag PyInstaller bundles generically; the build is
  reproducible from this tag if you would rather build it yourself.
- **Linux**: extract the archive and run `PreflopAdvisor/PreflopAdvisor`. The
  bundle carries Qt but uses the system's OpenGL, EGL and xkbcommon libraries.

The bundles ship no range trees beyond the heads-up demonstration one. Export
your own from Monker and point the Configuration tab at them.

Qt is included under the LGPLv3 (see
[qt.io/licensing](https://www.qt.io/licensing/)); the Qt libraries are kept as
separate files inside the bundle so they can be replaced. Everything else is
MIT, as in `LICENSE`.
