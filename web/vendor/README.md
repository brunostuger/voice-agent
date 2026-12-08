# vendor

Ready-made browser files from other projects, copied here so the page needs no build step and loads nothing from other sites. Each one comes from its npm package at the version below. The only change is a first line saying what the file is. The SHA-256 fingerprints are of the published files, so anyone can check that everything after that first line is exactly the published one (`tests/test_web.py` checks them on every run).

| File | What it is |
|---|---|
| `preact-htm.js` | [Preact](https://preactjs.com) (a small alternative to React, with the same way of building pages) with [htm](https://github.com/developit/htm), which lets the page write HTML-like templates in plain JavaScript. From `htm@3.1.1`, file `preact/standalone.module.js`.<br>SHA-256 `72284e8e9079c87817145df1110f74e8a2aa040b2fc384922e18dfcb46fc1fd7` |
| `elevenlabs-client.js` | [ElevenLabs' browser library](https://github.com/elevenlabs/packages/tree/main/packages/client) for talking to a voice agent, with LiveKit inside for the WebRTC audio. From `@elevenlabs/client@1.39.2`, file `dist/lib.iife.js` (ElevenLabs' own one-file build). The page loads it in the background after it opens.<br>SHA-256 `54010f83cf650c282c391131d5ff743f83ac020302d31b41e5059a4d2ebf2537` |
| `rawAudioProcessor.js` | A small audio helper the ElevenLabs library runs in the browser's audio thread. It's served from here instead of being built on the fly, so the page's security rules can stay strict. From `@elevenlabs/client@1.39.2`, file `worklets/rawAudioProcessor.js`.<br>SHA-256 `f882535462a5239d65b80dfe9dfb9ba2c67bedc4b087f42ee9433f487cec0326` |
| `LICENSE-*.txt` | The licenses these files come with: Preact and the ElevenLabs library are MIT, htm and LiveKit are Apache 2.0. ElevenLabs' file also includes LiveKit's own helpers (rxjs, protobuf, sdp and others) under MIT, Apache 2.0 or BSD licenses. |

To update one, download the new version from npm, put its fingerprint here (`shasum -a 256 <file>`), copy it over and add the first line again.
