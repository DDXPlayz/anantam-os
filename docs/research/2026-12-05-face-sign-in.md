# Face sign-in: Gaze and local face recognition (5 Dec 2026)

- **Gaze** (github.com/OwenCope/Gaze, gazeunlock.com): MIT-licensed Swift app, macOS 26+, Face ID-style unlock
  for the Mac lock screen. Panel under the notch (styles: connected, floating, Dynamic Island; solid, frosted or
  Liquid Glass), a drawn head mark that turns, nods, smiles and frowns, optional movement prompts (turn, nod,
  blink), password always works, face data encrypted on the Mac.
  - Recognition model: InsightFace ArcFace `w600k_r50` (buffalo_l). Weights are non-commercial research only;
    Gaze's NOTICE says the owner is asking InsightFace for permission. Not usable for Anantam.
  - Spoof model trained on a CC BY 4.0 Roboflow dataset; Face ID-style "native" animation clips also ship.
  - Notch panel flare idea credited to Glance (github.com/jonnyoo/glance, MIT).
  - Source files read: Sources/LockScreen/GazeFaceMark.swift, NotchPanelShape.swift, NativeUnlockAnimation.swift.
- **OpenCV model zoo**: YuNet (face detection, 5 landmarks) and SFace (128-d embedding, cosine threshold 0.363
  suggested), Apache-2.0, run with `cv2.FaceDetectorYN` / `cv2.FaceRecognizerSF` in opencv-python 4.10.
  Chosen for Anantam (ADR-0012).
- `uniface` (PyPI) and `deepface` download weights at runtime; InsightFace weights are non-commercial.
- **py_webauthn 3.0.1** (Duo Labs, BSD-3): registration/authentication verification; Chrome's virtual
  authenticator (CDP `WebAuthn.addVirtualAuthenticator`) is enough for automated browser checks.
- Cloud containers here cannot download from github.com or huggingface.co raw files, so the real face models
  are fetched on the server or the PC.
