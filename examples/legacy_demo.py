from tools.computer import ComputerController
import time

computer = ComputerController()

computer.open_app("TextEdit")

time.sleep(2)

computer.hotkey("command", "n")

time.sleep(1)

computer.type_text("Hello from Local AI Agent")

computer.screenshot(
    "output/screenshots/demo.png"
)