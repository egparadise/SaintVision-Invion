# 릴리스 워크플로를 시작하는 방법

실물 노드, 복원, 갱신, 전환처럼 오래 걸리는 시험은 `agent/claude/final-release`에 올리거나 직접 시작할 때만 돕니다. `main`에 합친 뒤에는 자동으로 돌지 않으므로, 필요할 때 `gh workflow run <파일> --ref main`으로 직접 시작합니다.

최종 SHA에서 무엇을 어떻게 시작하는지는 `python tools/collect_release_verdict.py starts`가 보여 줍니다.
