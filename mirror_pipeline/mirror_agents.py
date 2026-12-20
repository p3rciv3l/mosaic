"""Operator preference shared by the Mac and iPad receivers. No visit data."""

import argparse
from dataclasses import dataclass
from pathlib import Path
import tempfile


@dataclass(frozen=True)
class Model:
    name: str
    effort: str = 'low'

    @classmethod
    def resolve(cls, model):
        return model if isinstance(model, cls) else cls(model)


STANDARD = 'standard'
ASTRA = 'astra'
ULTRA = Model('gpt-6.3-astra', 'ultra')
SLOTS = {STANDARD: 8, ASTRA: 20}
LABELS = {STANDARD: 'Luna Fast · 8 workers + Astra review and Lens',
          ASTRA: 'Astra Ultra + Fast · 20 shared workers · increased usage'}


class AgentSettings:
    """Read once at selection. Retakes inherit the selection, including after a switch."""

    def __init__(self, path=None):
        self.path = path or Path.home() / 'Library/Application Support/Mosaic/agents.txt'

    def read(self):
        try:
            mode = self.path.read_bytes().strip().decode('ascii')
        except (OSError, UnicodeError):
            return STANDARD
        return mode if mode in SLOTS else STANDARD

    def save(self, mode):
        if mode not in SLOTS:
            raise ValueError('Unknown agent mode')
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as out:
            temp = Path(out.name)
            try:
                out.write((mode + '\n').encode('ascii'))
                out.flush()
                temp.replace(self.path)
            finally:
                temp.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(prog='mosaic agents', description='Choose the team for future visits on this Mac.')
    parser.add_argument('mode', nargs='?', choices=SLOTS)
    args = parser.parse_args()
    settings = AgentSettings()
    if args.mode:
        try:
            settings.save(args.mode)
        except OSError as exc:
            parser.error(f'Could not save agent mode. {exc}')
    print('Next visitor · ' + LABELS[settings.read()])
