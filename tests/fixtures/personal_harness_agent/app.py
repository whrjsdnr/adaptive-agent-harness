"""Repository-owned, CPU-only readiness fixture. Never run during static onboarding."""

import hashlib


def main():
    payload = b"AAH personal harness synthetic fixture" * 64
    digest = ""
    for _ in range(100):
        digest = hashlib.sha256(payload).hexdigest()
    print(digest)


if __name__ == "__main__":
    main()
