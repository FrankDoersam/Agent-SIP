"""Isolated CPU XTTS worker; model memory is released when process exits."""
import sys
import torch
from TTS.api import TTS

def main():
    wav, speaker, speed = sys.argv[1:]
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    model = TTS("tts_models/multilingual/multi-dataset/xtts_v2").to("cpu")
    model.tts_to_file(text=sys.stdin.read(), speaker=speaker, language="de",
                      speed=float(speed), file_path=wav)

if __name__ == "__main__":
    main()
