# joongyukvm

HDMI 캡처 동글과 CH9329로 다른 PC 화면을 보고 키보드와 마우스를 조작하는 Claude Code 스킬. Claude Code에서 `/joongyukvm`으로 부른다.

```mermaid
flowchart LR
    target["대상 PC"] -->|HDMI| capture["캡처 동글"]
    capture -->|USB| host["조작 PC"]
    host -->|Serial| bridge["CH9329"]
    bridge -->|USB HID| target
```

## 설치
```
git clone https://github.com/joongyu01/kvm ~/.claude/skills/joongyukvm
pip install pyserial opencv-python numpy pillow cv2-enumerate-cameras
python ~/.claude/skills/joongyukvm/kvm_viewer.py --selftest
```
업데이트: `git -C ~/.claude/skills/joongyukvm pull`

규칙과 사용법은 [SKILL.md](SKILL.md).
