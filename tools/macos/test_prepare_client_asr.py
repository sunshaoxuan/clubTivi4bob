import hashlib
import importlib.util
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch
import sys

class MacWorkerPackagingTests(unittest.TestCase):
    def exercise(self, architectures, fail_fast=False):
        spec=importlib.util.spec_from_file_location('asr_pack',Path(__file__).with_name('prepare_client_asr.py'))
        m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);cache=root/'build/client-asr';source=cache/'whisper.cpp';source.mkdir(parents=True)
            (source/'LICENSE').write_text('fixture')
            cpp=root/'tools/native/client_asr.cpp';cpp.parent.mkdir(parents=True);cpp.write_text('fixture')
            (cache/m.MODEL).write_bytes(b'model')
            app=root/'BobTV.app';(app/'Contents/MacOS').mkdir(parents=True)
            (app/'Contents/MacOS/BobTV').write_bytes(b'app')
            target=app/'Contents/Resources/ClientASR';target.mkdir(parents=True)
            (target/'bobtv-client-asr-avx2').write_bytes(b'stale')
            calls=[]
            def run(*args):
                calls.append(tuple(map(str,args)))
                if str(args[0])=='cmake' and '--build' in args and '-avx2' in str(args[2]) and fail_fast:
                    raise RuntimeError('synthetic compiler failure')
                if str(args[0])=='clang++':Path(args[-1]).write_bytes(Path(args[-1]).name.encode())
                if str(args[0])=='lipo':
                    output=args.index('-output');Path(args[output+1]).write_bytes(b'|'.join(Path(p).read_bytes() for p in args[2:output]))
            def capture(args,**kwargs):
                if args[0]=='git':return m.COMMIT+'\n'
                if args[0]=='lipo':return ' '.join(architectures)
                if args[0]=='xcrun':return '25.0'
                raise AssertionError(args)
            remux=types.ModuleType('prepare_client_remux');remux.prepare=lambda app:None
            with patch.object(m,'ROOT',root),patch.object(m,'MODEL_SHA',hashlib.sha256(b'model').hexdigest()),patch.object(m,'run',run),patch.object(m.subprocess,'check_output',capture),patch.dict(sys.modules,{'prepare_client_remux':remux}):
                if fail_fast:
                    with self.assertRaises(RuntimeError):m.prepare(app,'cmake')
                    return
                m.prepare(app,'cmake')
            configurations=[c for c in calls if c[0]=='cmake' and '-S' in c]
            for c in configurations:
                fast='-avx2' in c[c.index('-B')+1]
                for feature in m.INTEL_FEATURES:self.assertIn('-DGGML_'+feature+('='+'ON' if fast else '=OFF'),c)
                for feature in m.UNGUARDED_FEATURES:self.assertIn('-DGGML_'+feature+'=OFF',c)
            optimized=target/'bobtv-client-asr-avx2'
            if 'x86_64' in architectures:
                self.assertTrue(optimized.exists());self.assertIn(b'x86_64-avx2',optimized.read_bytes())
                if 'arm64' in architectures:self.assertIn(b'arm64',optimized.read_bytes())
                self.assertTrue(any(c[0]=='codesign' and c[-1]==str(optimized) for c in calls))
            else:self.assertFalse(optimized.exists())
            self.assertEqual(len(configurations),len(architectures)+('x86_64' in architectures))
    def test_universal_retains_portable_arm_and_guarded_intel(self):self.exercise(['x86_64','arm64'])
    def test_intel_build_has_signed_optimized_worker(self):self.exercise(['x86_64'])
    def test_arm_build_removes_stale_intel_optimization(self):self.exercise(['arm64'])
    def test_optimizer_compile_failure_blocks_packaging(self):self.exercise(['x86_64'],True)
