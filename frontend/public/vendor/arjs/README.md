# AR.js runtime assets

These files are pinned, self-hosted runtime assets for the marker-based AR
fallback. Self-hosting keeps camera startup independent of third-party CDNs.

- AR.js version: `3.4.8`
- Upstream: <https://github.com/AR-js-org/AR.js/tree/3.4.8>
- License: MIT (see `LICENSE`)

SHA-256 integrity inventory:

```text
4EE94344C7AA7AE2F006B0AA9AEB652FF7E8F9472BA0D7803A374CF14BEA7CCF  three.js/build/ar-threex.js
DC0487240DE94AAFAB0F6106C6D9FAF79B70F22DE0FAF3281D341E33EDD777ED  data/data/camera_para.dat
749618E935CD1DDC715ACC77DA1BCD7687A6D5DBC64E1F943A1E10FD6596E516  data/data/patt.hiro
310B3FAC7F71C702966831FF271213DA67C358CD0FBB982CC7DB174D8A9E2710  data/images/hiro.png
```

The detected outer black square is treated as `0.18 m`; the printable A4 page
must be printed at 100% scale and verified with a ruler.
