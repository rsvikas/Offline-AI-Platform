txt = open("focus_now.txt", encoding="utf-8", errors="replace").read()
for line in txt.splitlines():
    s = line.strip()
    if ("mCurrentFocus" in s or "mFocusedWindow" in s
            or "mAwake" in s or "mHoldingDisplay" in s
            or "Display Power" in s or "mUserActivity" in s and "=" in s):
        print(s[:170])