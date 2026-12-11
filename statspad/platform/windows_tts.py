# SPDX-License-Identifier: AGPL-3.0-or-later
"""Windows' own OneCore voices (Microsoft Mark / Zira / David) through WinRT: tts.py's second engine after Piper."""
import asyncio


class OneCore:
    name = "Windows"

    def __init__(self, prefer=("Mark", "Zira", "David")):
        from winrt.windows.media.speechsynthesis import SpeechSynthesizer
        from winrt.windows.storage.streams import DataReader
        self._DataReader = DataReader
        self.s = SpeechSynthesizer()
        voices = list(SpeechSynthesizer.all_voices)
        if not voices:
            raise RuntimeError("no Windows voices")
        pick = next((v for p in prefer for v in voices if p.lower() in v.display_name.lower()), voices[0])
        self.s.voice = pick
        self.label = "Windows · " + pick.display_name.replace("Microsoft ", "")

    async def _synth(self, text):
        stream = await self.s.synthesize_text_to_stream_async(text)
        n = stream.size
        r = self._DataReader(stream.get_input_stream_at(0))
        await r.load_async(n)
        b = bytearray(n)
        r.read_bytes(b)
        return bytes(b)

    def synth(self, text):
        return asyncio.run(self._synth(text))
