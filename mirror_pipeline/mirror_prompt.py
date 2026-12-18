"""Show one visit-bound confirmation on the Mac, outside the mirror window."""

import json
import subprocess
import sys
import time

PROMPTS = {
    'captcha': 'Allow Astra to make one attempt on the current PimEyes CAPTCHA?',
    'terms': 'Have you read the terms shown in Chrome and do you authorize accepting them?',
    'needs_operator': 'Have you completed this step in Chrome and want to resume this search?',
}


def confirm(step, cancel):
    # Tk must run on a main thread on macOS. Ending the visit closes the prompt.
    if cancel.is_set() or step['status'] not in PROMPTS:
        return False
    with subprocess.Popen([sys.executable, '-I', __file__], stdin=subprocess.PIPE,
                          text=True) as child:
        try:
            json.dump([step['status'], step['note'][:500]], child.stdin)
            child.stdin.close()
            deadline = time.monotonic() + 90
            while child.poll() is None:
                if cancel.wait(.1) or time.monotonic() >= deadline:
                    return False
            return child.returncode == 0 and not cancel.is_set()
        finally:
            if child.poll() is None:
                child.kill()


if __name__ == '__main__':
    import tkinter as tk
    from tkinter import messagebox

    action, detail = json.load(sys.stdin)
    window = tk.Tk()
    window.withdraw()
    window.attributes('-topmost', True)
    approved = messagebox.askyesno(title='Mirror', message=PROMPTS[action],
                                   detail=detail, default=messagebox.NO, parent=window)
    window.destroy()
    sys.exit(0 if approved else 1)
