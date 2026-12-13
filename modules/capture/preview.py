"""Preview one supported window without starting localization or navigation."""
from capture import Capture, SOURCE, windows
import cv2
import win32gui


def main():
    choices = []
    for hwnd, title, _ in windows():
        if not win32gui.IsIconic(hwnd) and win32gui.GetClientRect(hwnd)[2:] == SOURCE:
            choices.append(hwnd)
            print(f'{len(choices)}. {title}')
    if not choices:
        raise SystemExit('No visible window with a 1920x1080 client area.')
    choice = input('Window number: ').strip()
    if not choice.isdecimal() or not 1 <= int(choice) <= len(choices):
        raise SystemExit('Invalid window number.')
    name = 'Sky Capture - Esc to close'
    capture = Capture(choices[int(choice) - 1])
    try:
        cv2.namedWindow(name)
        while cv2.getWindowProperty(name, cv2.WND_PROP_VISIBLE) > 0:
            frame = capture.read()
            if frame is not None:
                cv2.imshow(name, cv2.cvtColor(frame[2], cv2.COLOR_RGB2BGR))
            if cv2.waitKey(10) == 27:
                break
    finally:
        capture.close()
        cv2.destroyAllWindows()


if __name__ == '__main__':
    main()
