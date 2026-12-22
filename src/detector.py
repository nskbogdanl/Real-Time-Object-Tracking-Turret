import os

os.environ["OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS"] = "0"

import sys
import time
import threading
from queue import Queue, Empty
from pathlib import Path

import cv2
import numpy as np
import torch
import serial
from ultralytics import YOLO
from serial.tools import list_ports

BASE_DIR = Path(__file__).resolve().parent.parent
MODEL_PATH = BASE_DIR / "models" / "santa_claus_weights.pt"

CONFIDENCE_THRESHOLD = 0.6

# Arduino settings
ARDUINO_PORT = None
BAUDRATE = 9600
SEND_INTERVAL = 0.05  # 20 Hz

# Camera settings
CAM_WIDTH = 1280
CAM_HEIGHT = 720
CAM_FPS = 90

CLASS_NAME = "Santa"

# PID parameters
KP = 0.1
KI = 0.005
KD = 0.03
ALPHA = 0.2
DEAD_ZONE = 15

stop_event = threading.Event()


def find_arduino_port():
    ports = list(list_ports.comports())
    keywords = ("arduino", "ch340", "cp210", "usb serial", "ttyacm", "ttyusb")

    for port in ports:
        text = f"{port.description} {port.manufacturer or ''} {port.device}".lower()
        if any(keyword in text for keyword in keywords):
            return port.device

    if sys.platform.startswith("win"):
        for port in ports:
            if port.device.upper().startswith("COM"):
                return port.device
    else:
        for port in ports:
            if "/ttyACM" in port.device or "/ttyUSB" in port.device:
                return port.device
    return None


def find_camera(max_cameras=10):
    for index in range(max_cameras):
        cap = cv2.VideoCapture(index, cv2.CAP_V4L2)
        if cap.isOpened():
            ret, frame = cap.read()
            if ret:
                print(f"✅ Camera found: {index}")
                return cap
        cap.release()
    return None


def ensure_arduino():
    global arduino
    ARDUINO_PORT = find_arduino_port()
    if ARDUINO_PORT is None:
        arduino = None
        return
    if arduino is None or not arduino.is_open:
        if arduino is not None:
            arduino.close()
        try:
            arduino = serial.Serial(ARDUINO_PORT, BAUDRATE, timeout=1)
            print(f"✅ Arduino reconnected on {ARDUINO_PORT}")
        except serial.SerialException:
            arduino = None


def camera_thread():
    global cap
    while not stop_event.is_set():
        ret, frame = cap.read()
        if not ret:
            print("❌ Failed to get frame")
            stop_event.set()
            break
        if frame_queue.full():
            try: frame_queue.get_nowait()
            except Empty: pass
        frame_queue.put_nowait(frame)

cam_thread = threading.Thread(target=camera_thread, daemon=True)
frame_queue = Queue(maxsize=1)

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
print(f"Using: {DEVICE}")

# Arduino settings
ARDUINO_PORT = find_arduino_port()
last_seen_time = time.time()
last_send_time = 0

arduino = None
if ARDUINO_PORT is not None:
    try:
        arduino = serial.Serial(ARDUINO_PORT, BAUDRATE, timeout=1)
        print(f"✅ Arduino connected on {ARDUINO_PORT}")
    except Exception as e:
        print(f"❌ Failed to connect to Arduino: {e}")
else:
    print("❌ Failed to find Arduino port")

print("0. Program started")
t0 = time.time()

model = YOLO(str(MODEL_PATH))
model.to(DEVICE)

print(f"1. Model loaded in {time.time() - t0:.2f} sec")

torch.set_num_threads(4)

print("2. Warming up model...")
dummy = np.zeros((CAM_HEIGHT, CAM_WIDTH, 3), dtype=np.uint8)
t_warm = time.time()

model(dummy, imgsz=640, device=DEVICE, verbose=False)

print(f"3. Warm-up completed in {time.time() - t_warm:.2f} sec")

print("4. Opening camera")
cap = find_camera()

if cap is None or not cap.isOpened():
    print("❌ Failed to open webcam")
    exit(1)

cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 3)
cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAM_WIDTH)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAM_HEIGHT)
cap.set(cv2.CAP_PROP_FPS, CAM_FPS)

print(f"5. Camera opened. FPS: {cap.get(cv2.CAP_PROP_FPS)}, " +
      f"Width: {cap.get(cv2.CAP_PROP_FRAME_WIDTH)}, Height: {cap.get(cv2.CAP_PROP_FRAME_HEIGHT)}")
print("Press 'q' to exit")

target_lost = True

error_x = 0
error_y = 0

filtered_x = None
filtered_y = None

santa_ids = [k for k, v in model.names.items() if v == CLASS_NAME]
if not santa_ids:
    raise ValueError(f"class '{CLASS_NAME}' not found in model.names")

cam_thread.start()

try:
    while not stop_event.is_set():
        try:
            frame = frame_queue.get(timeout=1)
        except Empty:
            continue

        ensure_arduino()

        frame_height, frame_width, _ = frame.shape

        results = model(
            frame,
            imgsz=640,
            conf=CONFIDENCE_THRESHOLD,
            device=DEVICE,
            verbose=False,
            classes=santa_ids
        )
        result = results[0]

        if len(result.boxes) > 0:
            frame_center_x = frame_width / 2
            frame_center_y = frame_height / 2

            best_idx = None
            min_distance = float("inf")

            for i, box in enumerate(result.boxes):
                x1, y1, x2, y2 = box.xyxy[0]
                box_center_x = (x1 + x2) / 2
                box_center_y = (y1 + y2) / 2

                distance = (
                    (box_center_x - frame_center_x) ** 2 +
                    (box_center_y - frame_center_y) ** 2
                    )

                if distance < min_distance:
                    min_distance = distance
                    best_idx = i

            for i, box in enumerate(result.boxes):
                x1, y1, x2, y2 = box.xyxy[0]
                conf = box.conf[0].item()
                class_index = int(box.cls[0])
                class_name = model.names[class_index]

                if i == best_idx:
                    if target_lost or arduino is None:
                        last_seen_time = time.time()
                        integral_x = 0
                        last_error_x = 0
                        integral_y = 0
                        last_error_y = 0
                        target_lost = False
                        filtered_x = None
                        filtered_y = None
                    else:
                        last_error_x = error_x
                        last_error_y = error_y

                    color = (0, 0, 255)

                    x_center = ((x1 + x2) / 2).item()
                    y_center = ((y1 + y2) / 2).item()
                    label = f"TARGET {conf:.2f}"

                    if arduino:
                        # EMA filtering
                        if filtered_x is None:
                            filtered_x = x_center
                            filtered_y = y_center
                        else:
                            filtered_x = ALPHA * filtered_x + (1 - ALPHA) * x_center
                            filtered_y = ALPHA * filtered_y + (1 - ALPHA) * y_center

                        # PID calculation
                        error_x = frame_center_x - filtered_x
                        error_y = frame_center_y - filtered_y

                        if abs(error_x) < DEAD_ZONE:
                            error_x = 0

                        if abs(error_y) < DEAD_ZONE:
                            error_y = 0

                        current_time = time.time()

                        dt = current_time - last_seen_time if current_time - last_seen_time > 0 else 0.0001
                        last_seen_time = time.time()

                        px = KP * error_x
                        py = KP * error_y

                        integral_x = max(-5000, min(5000, integral_x + error_x * dt))
                        integral_y = max(-5000, min(5000, integral_y + error_y * dt))

                        ix = KI * integral_x
                        iy = KI * integral_y

                        dx = KD * (error_x - last_error_x) / dt
                        dy = KD * (error_y - last_error_y) / dt

                        # P + I + D
                        servo_x = 90 + px + ix + dx
                        servo_y = 90 + py + iy + dy

                        # Clamp servo values to [0, 180]
                        servo_x = round(max(0, min(180, servo_x)), 2)
                        servo_y = round(max(0, min(180, servo_y)), 2)

                        current_time = time.time()
                        if current_time - last_send_time >= SEND_INTERVAL:
                            msg = f"{servo_x},{servo_y}\n"
                            print(f"Sending to Arduino: {msg.strip()}")
                            try:
                                arduino.write(msg.encode())
                            except Exception as e:
                                print(f"Error sending to Arduino: {e}")
                            last_send_time = current_time
                    else:
                        print(f"Arduino not connected, center of target: {x_center}, {y_center}")
                else:
                    color = (0, 255, 0)
                    label = f"Santa {conf:.2f}"

                cv2.rectangle(frame, (int(x1), int(y1)), (int(x2), int(y2)), color, 2)
                cv2.putText(frame, label, (int(x1), int(y1) - 10),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2)
        else:
            if time.time() - last_seen_time < 0.2:
                print("Santa disappeared, waiting...")
            elif not target_lost:
                print("Santa lost, timeout reached")
                target_lost = True
                if arduino:
                    try:
                        arduino.write(b"90,90\n")
                    except Exception as e:
                        print(f"Error sending to Arduino: {e}")

        cv2.imshow("YOLO Webcam", frame)

        if cv2.waitKey(1) & 0xFF == ord('q'):
            if arduino:
                print("EXIT")
                try:
                    arduino.write(b"90,90\n")
                    time.sleep(0.2)
                except Exception as e:
                    print(f"Error sending to Arduino: {e}")
            break
finally:
    cap.release()
    cv2.destroyAllWindows()
    stop_event.set()
    cam_thread.join(timeout=2)
    if arduino and arduino.is_open:
        arduino.close()