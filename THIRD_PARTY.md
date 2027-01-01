# Third-party components

The MIT license covers the original Social Pulse MCP source, documentation, and Codex skill in this repository. The locked dependencies, browser binaries, and model files have their own licenses.

| Component | Role |
| --- | --- |
| [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | MCP protocol and FastMCP server |
| [Playwright](https://github.com/microsoft/playwright) and [Chromium](https://www.chromium.org/) | Browser automation and rendering public Instagram pages |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) and [HTTPX](https://github.com/encode/httpx) | Metadata resolution and temporary media downloads |
| [Apify Client](https://github.com/apify/apify-client-python) | Optional external actor integration |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and [Whisper base weights](https://huggingface.co/Systran/faster-whisper-base) | Local speech transcription |
| [RapidOCR](https://github.com/RapidAI/RapidOCR), [ONNX Runtime](https://github.com/microsoft/onnxruntime), [PyAV](https://github.com/PyAV-Org/PyAV), [NumPy](https://numpy.org/), and [OpenCV](https://opencv.org/) | Video decoding and local frame text recognition |

The full Python dependency set is recorded in the lockfile. A source checkout excludes virtual environments, browser binaries, downloaded Whisper weights, credentials, and Reel media. If redistributing a bundled installer or container, review the licenses and notice requirements of the actual bundled packages, models, and binaries.

Platform terms apply to collection and use even when a provider can reach the content. Creator rights also apply to their media and text. Third-party integrations and retrieved content are outside this project's MIT license.
