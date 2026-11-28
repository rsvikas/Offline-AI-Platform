# Reference image for the Creator Portal — FastAPI backend **and** the static UI
# served from the same origin, so testers only need one URL.
#
# Build (from the REPOSITORY ROOT so the in-repo knowledge-DB builder ships too):
#   docker build -f creator-portal/Dockerfile -t creator-portal .
#
# Run (single URL):
#   docker run --rm -p 8000:8000 creator-portal
#   # -> open http://localhost:8000/     (API docs at /docs)
#
# Optional Android packaging (ENABLE_ANDROID_BUILD=true) — see the commented
# layers at the bottom. The cloud-VM guide in creator-portal/backend/README.md
# is the recommended path for real APK builds.
#
# Guarantees: WORK_DIR lives outside the source tree (/data), and the portal
# never writes to app/src/main/assets/ — staged Android builds always run
# against an isolated copy under WORK_DIR.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    WORK_DIR=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ---- Python dependencies (cached independently of the source) --------------
COPY creator-portal/backend/requirements.txt /app/creator-portal/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/creator-portal/backend/requirements.txt

# ---- Application, static UI and the knowledge-DB builder -------------------
# The in-image layout mirrors the repository, so the defaults derived from
# app/config.py (FRONTEND_DIR, BUILDER_SCRIPT, ANDROID_PROJECT_DIR) just work.
COPY creator-portal/backend/app /app/creator-portal/backend/app
COPY creator-portal/frontend /app/creator-portal/frontend
COPY tools /app/tools

RUN mkdir -p /data

EXPOSE 8000
WORKDIR /app/creator-portal/backend
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# ---------------------------------------------------------------------------
# Optional: Android build toolchain (ENABLE_ANDROID_BUILD=true)
#
# Real APK builds need a JDK, the Android SDK and the Gradle project inside the
# image. Add these layers and build with `--build-arg WITH_ANDROID=true`
# (the build context is already the repository root, so the Gradle project and
# `gradlew` are available):
#
#   ARG WITH_ANDROID=false
#   RUN if [ "$WITH_ANDROID" = "true" ]; then \
#         apt-get update && apt-get install -y --no-install-recommends \
#             openjdk-17-jdk-headless unzip && rm -rf /var/lib/apt/lists/* && \
#         mkdir -p /opt/android-sdk/cmdline-tools && \
#         curl -fsSL -o /tmp/clt.zip \
#             https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip && \
#         unzip -q /tmp/clt.zip -d /opt/android-sdk/cmdline-tools && \
#         mv /opt/android-sdk/cmdline-tools/cmdline-tools \
#            /opt/android-sdk/cmdline-tools/latest && \
#         rm /tmp/clt.zip && \
#         yes | /opt/android-sdk/cmdline-tools/latest/bin/sdkmanager --licenses >/dev/null && \
#         /opt/android-sdk/cmdline-tools/latest/bin/sdkmanager \
#             "platforms;android-36" "build-tools;36.0.0" "platform-tools" >/dev/null ; \
#       fi
#
#   ENV JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 \
#       ANDROID_HOME=/opt/android-sdk \
#       ANDROID_SDK_ROOT=/opt/android-sdk \
#       ENABLE_ANDROID_BUILD=true
#
#   COPY gradle /app/gradle
#   COPY gradlew gradle.properties settings.gradle.kts build.gradle.kts /app/
#   COPY app /app/app
#   COPY core /app/core
#
# Keep `WORK_DIR` on a writable volume: each Android job stages a full copy of
# the Gradle project there, and the build output is large.
# ---------------------------------------------------------------------------
