import sys

if sys.version_info[:2] >= (3, 13):
    from pathlib import UnsupportedOperation
else:
    # pathlib raises plain NotImplementedError for unsupported operations before 3.13
    UnsupportedOperation = NotImplementedError


__all__ = [
    'UnsupportedOperation',
]
