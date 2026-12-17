"""The memory demo: the SAME task 3 times in Calculator. Run 1 plans with the AI; runs 2-3 replay from Hindsight.
The answer is read back from Calculator each time, so 'OK' means the real display is right."""
import os
import random
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent"))
import fastagent  # noqa: E402
import ghosthands  # noqa: E402
import guard  # noqa: E402


def display():
    import uiautomation as auto
    d = auto.WindowControl(searchDepth=1, Name="Calculator").TextControl(AutomationId="CalculatorResults")
    return d.Name.replace("Display is", "").strip().replace(",", "") if d.Exists(1) else "?"


if __name__ == "__main__":
    guard.resume(); guard.start()
    if fastagent.find_app_window("Calculator") is None:
        subprocess.Popen("calc.exe", shell=True); time.sleep(3)
    a, b = random.randint(11, 99), random.randint(11, 99)
    goal = "calculate %d times %d" % (a, b)
    print("GOAL:", goal, " expected", a * b)
    for run in (1, 2, 3):
        ghosthands.do(fastagent.find_app_window("Calculator"), "Clear", "press")
        r = fastagent.run("Calculator", goal)
        got = display()
        print("Run %d: %5.2fs  %-16s answer=%s %s" % (run, r["seconds"], "memory replay" if r["replay"] else "AI plan",
                                                    got, "OK" if got == str(a * b) else "WRONG"))
        if run < 3:
            time.sleep(9)            # Hindsight indexes the new memory in the background
