"""動效工廠：全 app 唯一產生動畫的地方。

全域約束（見 CONTEXT.md「動效」）：≤250ms、無彈跳。系統的「減少動態」
偏好 Qt 讀不到，緩解手段就是「短促且低調」——時長上限由 animator()
強制，緩動曲線固定 OutCubic（單調、不衝過頭），兩者都有測試把關
（見 tests/test_motion.py）。

三個消費者：DropZone drag-over 過渡、兩種進度條的數值插值、佇列側欄
滑出。場景切換刻意不做 crossfade——那是有意義的狀態轉換，瞬間切換
反而誠實。

用法是「建一次、重複推」：動畫物件在元件 __init__ 建好（parent 綁元件，
元件銷毀即收），之後每次改值呼叫 glide()。進度事件每秒來好幾次，
不該每次都生一個新動畫物件。
"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QObject, QPropertyAnimation

# 全域時長上限：超過就不是「短促低調」了
MAX_DURATION_MS = 250

# 無彈跳：OutCubic 單調遞增且不衝出 [0, 1]
EASING = QEasingCurve.Type.OutCubic

DURATION_FAST = 120  # 進度數值插值（細條與環形）
DURATION_TRANSITION = 150  # DropZone drag-over 進出
DURATION_SLIDE = 200  # 佇列側欄滑出／收合


def animator(target: QObject, property_name: bytes, *, duration: int) -> QPropertyAnimation:
    """建一個可重複使用的屬性動畫（時長與緩動由此處強制）。

    parent 綁 target：元件銷毀時動畫跟著收，不會對已死的物件寫屬性。
    """
    if not 0 < duration <= MAX_DURATION_MS:
        raise ValueError(f"動效時長須在 1–{MAX_DURATION_MS}ms 之間，收到 {duration}")
    animation = QPropertyAnimation(target, property_name, target)
    animation.setDuration(duration)
    animation.setEasingCurve(EASING)
    return animation


def glide(animation: QPropertyAnimation, start, end) -> bool:  # noqa: ANN001
    """從 start 平滑推進到 end，回傳「是否真的啟動了動畫」。

    先 stop() 再判斷是否要重啟：若上一段動畫還在跑而新目標剛好等於當下
    的值，直接 return 會讓舊動畫繼續衝向舊終點——切過去又切回來時，
    使用者會看到面板先跑完再瞬間跳回。

    回傳值是契約的一部分：沒有可動的距離時 finished 永遠不會發射，
    把收尾動作掛在 finished 上的呼叫端必須自己補上終態，否則會卡在
    半路（例如側欄停在 0 寬卻沒真的隱藏）。
    """
    animation.stop()
    if start == end:
        return False
    animation.setStartValue(start)
    animation.setEndValue(end)
    animation.start()
    return True
