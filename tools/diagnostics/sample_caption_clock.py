"""Run an offscreen Flutter caption sampler using local, decoded media evidence."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import wave
import zlib


def local_file(root, value):
    path = (root / value).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError('Capture files must exist inside the capture directory')
    return path


def synthetic_frame(path):
    # A decoded image fixture, kept distinct from the caption overlay.
    width, height = 320, 180
    pixels = b''.join(b'\0' + bytes((24, 40, 64)) * width for _ in range(height))
    def chunk(kind, payload):
        return struct.pack('>I', len(payload)) + kind + payload + struct.pack(
            '>I', zlib.crc32(kind + payload) & 0xffffffff)
    path.write_bytes(b'\x89PNG\r\n\x1a\n' +
                     chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
                     chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b''))


def prepare_fixture(root, output):
    fixture = json.loads((root / 'clock-fixture.json').read_text())
    frame = output / 'synthetic-frame.png'
    synthetic_frame(frame)
    return {
        'scope': 'synthetic offscreen wiring check',
        'liveAccepted': False,
        'pcmFile': str(root / 'fixture-clock.wav'),
        'pcmOrigin': 0,
        'frameOrigin': 0,
        'frames': [{'pts': 0, 'path': str(frame)}],
        'duration': 34,
        'stepHz': 60,
        'adStart': fixture['adStart'],
        'movieReturn': fixture['adEnd'],
        'availableAt': 23,
        'fitCueIds': fixture['fitCues'],
        'heldOutCueIds': fixture['heldOut'],
        'cues': [{**cue, 'start': cue['start'] - fixture['referenceOffset'],
                  'end': cue['end'] - fixture['referenceOffset']} for cue in fixture['cues']],
        'pcmOnsetMethod': 'fixture amplitude threshold, 10 ms bins',
        'pcmOnsetResolutionSeconds': .01,
    }


def prepare_capture(path):
    data = json.loads(path.read_text())
    root = path.parent.resolve()
    data['pcmFile'] = str(local_file(root, data['pcmFile']))
    for frame in data['frames']:
        frame['path'] = str(local_file(root, frame['path']))
    data['scope'] = 'local decoded media replay'
    data['liveAccepted'] = False
    return data


def validate(data, output):
    if not data['frames'] or not data['cues']:
        raise ValueError('Decoded frames and aligned subtitle cues are required')
    if not 1 <= data['stepHz'] <= 120:
        raise ValueError('Sample frequency must be between 1 and 120 Hz')
    if not 0 <= data['adStart'] < data['movieReturn'] < data['duration'] <= 600:
        raise ValueError('Invalid media or advert interval')
    fit, holdout = set(data['fitCueIds']), set(data['heldOutCueIds'])
    if not fit or not holdout or fit & holdout:
        raise ValueError('Calibration and independent cues must be disjoint')
    if any(c['id'] in holdout and 'pcmOnset' not in c for c in data['cues']):
        raise ValueError('Independent cues need a measured decoded PCM onset')
    if data['frames'][0]['pts'] > 0:
        raise ValueError('Frame clock must begin at or before media time zero')
    if any(a['pts'] >= b['pts'] for a, b in zip(data['frames'], data['frames'][1:])):
        raise ValueError('Frame timestamps must strictly increase')
    pcm_file = Path(data['pcmFile'])
    with wave.open(str(pcm_file)) as source:
        if source.getsampwidth() != 2 or source.getnchannels() != 1:
            raise ValueError('PCM must be mono signed 16-bit WAV')
        rate = source.getframerate()
        count = source.getnframes()
        pcm = source.readframes(count)
    if data['pcmOrigin'] > 0 or data['pcmOrigin'] + count / rate < data['duration']:
        raise ValueError('PCM must cover the complete replay clock')
    raw = output / 'decoded.pcm'
    raw.write_bytes(pcm)
    data.update(pcmRaw=str(raw), sampleRate=rate, pcmSamples=count)
    evidence = [pcm_file] + [Path(f['path']) for f in data['frames']]
    data['inputSha256'] = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in evidence}
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument('--fixture-root', type=Path)
    choice.add_argument('--capture', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    data = (prepare_fixture(args.fixture_root.resolve(), output) if args.fixture_root
            else prepare_capture(args.capture.resolve()))
    normalized = output / 'capture.json'
    normalized.write_text(json.dumps(validate(data, output), ensure_ascii=False, indent=2))
    repository = Path(__file__).resolve().parents[2]
    # Flutter resolves this temporary test against the repository package config.
    with tempfile.TemporaryDirectory(prefix='bobtv-caption-test-') as temporary:
        test = Path(temporary) / 'caption_clock_test.dart'
        shutil.copyfile(Path(__file__).with_name('caption_clock_probe.dart'), test)
        import os
        environment = dict(os.environ, BOBTV_CAPTION_CAPTURE=str(normalized))
        result = subprocess.run(['flutter', 'test', str(test), '--no-pub',
                                 '--reporter', 'expanded'], cwd=repository, env=environment)
    (output / 'exit-status.json').write_text(json.dumps({'exitCode': result.returncode,
                                                         'scope': data['scope']}))
    raise SystemExit(result.returncode)


if __name__ == '__main__':
    main()
