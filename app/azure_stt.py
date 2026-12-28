"""Azure streaming recognition for telephone PCM."""
import asyncio
import audioop
import azure.cognitiveservices.speech as speech

async def recognize(queue, cfg):
    config = speech.SpeechConfig(subscription=cfg["azure_key"], region=cfg["azure_region"])
    config.speech_recognition_language = cfg.get("azure_language", "de-DE")
    config.set_property(speech.PropertyId.Speech_SegmentationSilenceTimeoutMs, "1000")
    stream = speech.audio.PushAudioInputStream(stream_format=speech.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1))
    rec = speech.SpeechRecognizer(speech_config=config, audio_config=speech.audio.AudioConfig(stream=stream))
    phrases = speech.PhraseListGrammar.from_recognizer(rec)
    for phrase in cfg.get("stt_phrases", "Heizöl,Mörlenbach,Wald-Michelbach,Birkenau,Rimbach,Hauptstraße").split(","):
        if phrase.strip():
            phrases.addPhrase(phrase.strip())
    task = asyncio.create_task(asyncio.to_thread(lambda: rec.recognize_once_async().get()))
    state = None
    try:
        async with asyncio.timeout(25):
            while not task.done():
                try:
                    pcm = await asyncio.wait_for(queue.get(), .2)
                except asyncio.TimeoutError:
                    continue
                pcm, state = audioop.ratecv(pcm, 2, 1, 24000, 16000, state)
                stream.write(pcm)
            result = await task
            if result.reason == speech.ResultReason.Canceled:
                raise RuntimeError("Azure speech recognition canceled")
            return result.text if result.reason == speech.ResultReason.RecognizedSpeech else ""
    except TimeoutError:
        return ""
    finally:
        stream.close()
        if not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), 3)
            except asyncio.TimeoutError:
                task.cancel()
