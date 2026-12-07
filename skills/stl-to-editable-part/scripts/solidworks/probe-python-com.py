"""Read-only probe of both Python COM clients against one existing SolidWorks."""
from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import struct
import sys


def member(obj, name):
    value = getattr(obj, name)
    return value() if callable(value) else value


def probe(year=None):
    result = {'status': 'environment_error', 'isolated': sys.prefix != sys.base_prefix,
              'python_executable': sys.executable, 'python_bits': struct.calcsize('P')*8,
              'packages': {}}
    if os.name != 'nt' or result['python_bits'] != 64 or not result['isolated']:
        result['reason'] = 'Use an isolated 64-bit Windows Python environment.'
        return result, 2
    for name in ('pywin32', 'comtypes'):
        try:
            result['packages'][name] = version(name)
        except PackageNotFoundError:
            result['reason'] = 'Missing package: '+name
            return result, 2
    try:
        import pythoncom
        import win32com.client
        import comtypes.client
        for module in (pythoncom, win32com.client, comtypes.client):
            if not Path(module.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()):
                raise ImportError('COM modules must come from the selected virtual environment.')
    except (ImportError, OSError) as error:
        result['reason'] = str(error)
        return result, 2
    pythoncom.CoInitialize()
    try:
        progid = 'SldWorks.Application'+('.'+str(year-1992) if year else '')
        result.update(status='connection_error', prog_id=progid)
        # Attach only. Do not create a second CAD instance or touch documents.
        pywin = win32com.client.GetActiveObject(progid)
        ctypes_client = comtypes.client.GetActiveObject(progid, dynamic=True)
        first = {'revision': str(member(pywin, 'RevisionNumber')),
                 'process_id': int(member(pywin, 'GetProcessID'))}
        second = {'revision': str(member(ctypes_client, 'RevisionNumber')),
                  'process_id': int(member(ctypes_client, 'GetProcessID'))}
        result.update(pywin32=first, comtypes=second)
        if first != second or (year and int(first['revision'].split('.')[0])+1992 != year):
            result['reason'] = 'The clients did not resolve the same requested SolidWorks instance.'
            return result, 3
        result.update(status='connected', document_count=int(member(pywin, 'GetDocumentCount')))
        return result, 0
    except Exception as error:
        result.update(status='connection_error', reason=str(error),
                      hresult=getattr(error, 'hresult', None),
                      hint='Check CAD readiness and the current Windows user/session. A sandbox may not see the desktop ROT. Do not repeatedly Dispatch or change COM registration.')
        return result, 3
    finally:
        pythoncom.CoUninitialize()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', type=int, help='requested SolidWorks year; omit to use the default ProgID')
    args = parser.parse_args()
    if args.version is not None and not 2010 <= args.version <= 2040:
        parser.error('--version must be a supported SolidWorks year')
    result, code = probe(args.version)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    raise SystemExit(code)


if __name__ == '__main__':
    main()
