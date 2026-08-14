"""Live Link Face blendshape 数组的顺序（index → name）。

⚠️ 这是 **真实 Live Link Face app（packet version 6）线格式的索引顺序**，
与 pylivelinkface / UE LiveLinkFace 该版本的枚举一致 —— 已在真机抓包验证：
    version(int32 LE) + '$'+uuid(37B) + name_len(BE) + name + frame_info + 61×float(BE)

顺序特点：从眼睛组开头（EyeBlinkLeft = 0），不是 Apple 字母序（browDownLeft 开头）。
若实测表情错位，优先怀疑此表顺序。

- index 0..51  : blendshape 系数（0..1）
- index 52..54 : headYaw / headPitch / headRoll（弧度制）
- index 55..60 : 左右眼旋转曲线（本桥接器暂不使用）
"""

BLEND_SHAPE_NAMES: list[str] = [
    "eyeBlinkLeft",        # 0
    "eyeLookDownLeft",     # 1
    "eyeLookInLeft",       # 2
    "eyeLookOutLeft",      # 3
    "eyeLookUpLeft",       # 4
    "eyeSquintLeft",       # 5
    "eyeWideLeft",         # 6
    "eyeBlinkRight",       # 7
    "eyeLookDownRight",    # 8
    "eyeLookInRight",      # 9
    "eyeLookOutRight",     # 10
    "eyeLookUpRight",      # 11
    "eyeSquintRight",      # 12
    "eyeWideRight",        # 13
    "jawForward",          # 14
    "jawLeft",             # 15
    "jawRight",            # 16
    "jawOpen",             # 17
    "mouthClose",          # 18
    "mouthFunnel",         # 19
    "mouthPucker",         # 20
    "mouthLeft",           # 21
    "mouthRight",          # 22
    "mouthSmileLeft",      # 23
    "mouthSmileRight",     # 24
    "mouthFrownLeft",      # 25
    "mouthFrownRight",     # 26
    "mouthDimpleLeft",     # 27
    "mouthDimpleRight",    # 28
    "mouthStretchLeft",    # 29
    "mouthStretchRight",   # 30
    "mouthRollLower",      # 31
    "mouthRollUpper",      # 32
    "mouthShrugLower",     # 33
    "mouthShrugUpper",     # 34
    "mouthPressLeft",      # 35
    "mouthPressRight",     # 36
    "mouthLowerDownLeft",  # 37
    "mouthLowerDownRight", # 38
    "mouthUpperUpLeft",    # 39
    "mouthUpperUpRight",   # 40
    "browDownLeft",        # 41
    "browDownRight",       # 42
    "browInnerUp",         # 43
    "browOuterUpLeft",     # 44
    "browOuterUpRight",    # 45
    "cheekPuff",           # 46
    "cheekSquintLeft",     # 47
    "cheekSquintRight",    # 48
    "noseSneerLeft",       # 49
    "noseSneerRight",      # 50
    "tongueOut",           # 51
    "headYaw",             # 52
    "headPitch",           # 53
    "headRoll",            # 54
    "leftEyeYaw",          # 55
    "leftEyePitch",        # 56
    "leftEyeRoll",         # 57
    "rightEyeYaw",         # 58
    "rightEyePitch",       # 59
    "rightEyeRoll",        # 60
]

NUM_BLEND_SHAPES = len(BLEND_SHAPE_NAMES)  # 61
