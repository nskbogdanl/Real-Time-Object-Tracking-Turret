# Real-Time Object Tracking Turret
Real-time computer vision system that searches target classes (Santas) using ultralytics, if found, calculates and gives instructions for aiming to Arduino, that controls a dual-axis servo turret.

## Preview (a little bit outdated):
<img src="./media/test_video.webp" width="300" alt="First Prototype">

## Tech Stack

- **Python** - Core application language.
- **C++** - Arduino's language.
- **OpenCV** - Video capture and visualization.
- **Ultralytics (YOLO26)** - Object detection.
- **PyTorch** - Neural network inference.
- **NumPy** - Numerical operations.
- **PySerial** - Arduino serial communication.
- **Arduino** - Servo motor control.
- **CUDA/ROCm** - GPU acceleration.

## BOM (Bill of Materials)

- Arduino UNO R4 wifi
- 2x MG996R servos
- 2x capacitors: 6.3V, 2300 µF (to prevent brownout during peak loads)

## Features

-  Cross-platform support (Windows/Linux) and CUDA/ROCm support
-  Auto-detection of Arduino's port
-  Auto-reconnect to Arduino
-  Real-time webcam video processing in separate thread
-  Object detection using Ultralytics YOLO26 in main thread
-  Selects object (class: Santa) closest to frame center as target
-  EMA filtering - wasn't really necessary, but it fixes a small jitter
-  Dead zone - servos can't aim absolute precisely, so I added small error tolerance to save the PID logic's sanity.
-  PID control - made for smoother aiming
-  Controls 2-axis servo system via Arduino (Serial)

## Behavior Logic

- Red box → active target  
- Green boxes → other detections  
- If target lost (threshold: 200ms) → servos stop 

## Project Structure

```
│
├── src/
│ ├── detector.py
│ └── arduino.ino
│
├── models/    # YOLO-Weights (under AGPL-3.0)
│ ├── LICENSE    # AGPL-3.0 for weights, used here
│ ├── NOTICE.txt
│ └── santa_claus_weights.pt
│
├── media/
│ ├── *.jpg
│ ├── *.webp
│ └── *.mp4
│
├── cad/    # 3D-Models from CAD: Kompas-3D
│ ├── stl/    # Turret parts for 3D-printing
│ │ └── *.stl
│ └── source/
│   ├── *.m3d   # Kompas 3D Part
│   └── *.a3d   # Kompas 3D Assembly
│
├── LICENSE # Main (MIT) License
└── README.md
```

## How It Works

1. Webcam streams frames
2. YOLO runs inference on each frame (`imgsz=640`, `conf=0.5`).
   - Detections are filtered for the `Santa` class.
   - The box **closest to the frame center** is selected as the active target (red).
   - All other `Santa` detections are drawn in green.
3. The target's pixel position is smoothed with an Exponential Moving Average to reduce jitter
4. If the error (distance from frame center) is below `DEAD_ZONE = 15` pixels, it is clamped to `0`. This prevents micro-oscillations of the servos when the target is already centered.
5. The error is fed into a standard PID loop:
   | Parameter | Value | Role |
   |-----------|-------|------|
   | KP | 0.1 | Proportional - reacts to current offset |
   | KI | 0.005 | Integral - eliminates steady-state drift |
   | KD | 0.03 | Derivative - damps overshoot |
   ```
   output = 90 + KP*error + KI*Σ(error*dt) + KD*(error-last_error)/dt # Converts to servo command
   ```
6. The result is sent to Arduino at **20 Hz** (`SEND_INTERVAL = 0.05 s`) in the format:
   ```
   x,y\n
   ```
   - x → servoX (0-180)
   - y → servoY (0-180)
   - 90 = stop, 180 = max speed CW, 0 = max speed CCW
7. **Target lost** - if no `Santa` box is detected for **0.2 s**, the servos are commanded back to neutral (`90,90`).
   - The PID state (integral, derivative, EMA) resets on the next detection to avoid a "kick".
   - Arduino-side watchdog (500 ms) independently stops servos if no data arrives.

## Installation

```bash
pip install opencv-python ultralytics torch numpy pyserial
```

## Run Project

```bash
python src/detector.py
```

Exit:
```
q
```

## Communication Protocol

Python → Arduino:

```
x,y
```

Example:
```
120,45
```

## Model Comparison

| Model | Dataset train | Dataset eval | Precision | Recall | mAP50 | mAP50-95 | Inference (median)| Speedup |
|---|---|---|---|---|---|---|---|---|
| YOLO26m | old | old | 0.838 | 0.755 | 0.789 | 0.532 | 8.05ms | 1.00x |
| YOLO26m | old | final | 0.649 | 0.853 | 0.620 | 0.348 | 8.05ms | 1.00x |
| YOLO26s | pre-final | pre-final |0.950 | 0.903 | 0.954 | 0.674 | 5.09ms | 1.58x |
| YOLO26s | final | final | 0.881 | 0.868 | 0.883 | 0.651 | 5.14ms | 1.57x |
| YOLO26n | final | final | 0.939 | 0.830 | 0.891 | 0.635 | 4.31ms | 1.87x |

**Dataset changes:** removed the "not a santa" class, reduced negative samples to ~10-15%, made them harder, cleaned and edited old data labeling and added more Santa images.

**Conclusion:** For my task and pretty small dataset (~500 images), the smallest model is more than enough, which is very good news: it gives me higher FPS and lower latency for targeting. Compared to the YOLO26m baseline on the final validation set, YOLO26n is 1.87x faster and improves mAP50 from 0.620 to 0.891 and mAP50-95 from 0.348 to 0.635. This gain comes from both the new data and retraining, not from the smaller architecture itself. While editing the dataset and evaluating the models, I found that my model performed poorly in scenes with 3+ objects (pre-final dataset). I fixed this by simply adding ~25 such images to the dataset, and in my tests the model then detected these cases reliably.

## Optimizations Used

- Lightweight model: YOLO26n has the lowest inference time of the tested models (see [Model Comparison](#model-comparison)).
- YOLO-model warm-up - reduces initial inference latency.
- Threaded video capture: frames are read in a separate thread, while inference runs in the main thread.
- PyTorch thread limit - limits PyTorch CPU threads at 4 threads.
- MJPG capture format - requests compressed frames to allow higher camera FPS (without it, my 90 FPS camera ran at only 10 FPS)
- Latest-frame buffer: a single-slot queue drops old frames to keep latency lower.
- Fixed inference size (640)
- Rate-Limited Serial Communication

## TODO
- [X] Rebuild the dataset to improve the model's performance: delete class "not a santa", reduce the quantity of negative samples (to ~10-15%) and make them more difficult, add more images with Santa
- [X] Compare the difference before and after
- [X] Train the lighter model ~~(yolo26s)~~ yolo26n
- [X] Add this new model to comparison
- [X] Add the analysis in README
- [ ] Make a new, better hull, install sliding contact and camera on it
- [ ] Tune the PID and EMA
- [ ] Replace the old preview in GitHub

## Author

Bogdan Lomp  
GitHub: [Real-Time Object Tracking Turret](https://github.com/nskbogdanl/Real-Time-Object-Tracking-Turret)
