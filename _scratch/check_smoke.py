pid = open("final_pid.txt").read().strip()
print("PID:", pid if pid else "NOT RUNNING")
log = open("final_logcat.txt", encoding="utf-8", errors="replace").read()
patterns = ["FATAL EXCEPTION", "AndroidRuntime", "SQLiteException",
            "IllegalStateException", "UnsatisfiedLinkError", "no such module"]
hits = [l[:180] for l in log.splitlines() if any(p in l for p in patterns)]
print("crash-pattern matches:", len(hits))
for h in hits[:15]:
    print(h)
print("lines mentioning com.offlineai.platform:",
      sum(1 for l in log.splitlines() if "com.offlineai.platform" in l))