import { useEffect, useState } from 'react';
import { fetchUserFiles } from '@/shared/api/userFiles';
import { fetchRunArtifacts } from '@/shared/api/runArtifactObservation';

export function useModelFileSize(project: string, regSha256: string, runId: string, manualSize: string) {
  const digest = regSha256.trim().toLowerCase();
  const sizeKey = project && /^[a-f0-9]{64}$/.test(digest)
    ? JSON.stringify([project, digest, runId]) : '';
  const [sizeRead, setSizeRead] = useState<{ key: string; size?: number } | null>(null);
  useEffect(() => {
    if (!sizeKey) return;
    const controller = new AbortController();
    const { signal } = controller;
    async function lookup() {
      if (runId) {
        const run = await fetchRunArtifacts(project, runId).catch(() => null);
        const file = run?.runId === runId && run.artifacts.find(
          item => item.verified && item.checksumSha256 === digest);
        if (file) return file.byteSize;
      }
      let cursor: string | null = null;
      do {
        if (signal.aborted) return;
        const page = await fetchUserFiles(project, cursor, signal);
        const match = page.items.find(item => item.sha256 === digest);
        if (match) return match.sizeBytes;
        cursor = page.nextCursor;
      } while (cursor);
    }
    void lookup().catch(() => undefined).then(size => {
      if (!signal.aborted) setSizeRead({ key: sizeKey, size });
    });
    return () => controller.abort();
  }, [sizeKey, project, runId, digest]);
  const checkingSize = !!sizeKey && sizeRead?.key !== sizeKey;
  const knownSize = sizeRead?.key === sizeKey ? sizeRead.size : undefined;
  const regByteSize = knownSize === undefined ? manualSize : String(knownSize);
  const byteSizeNum = Number(regByteSize.trim());
  const sizeValid = !checkingSize && /^\d+$/.test(regByteSize.trim()) && Number.isSafeInteger(byteSizeNum) && byteSizeNum > 0;
  return { checkingSize, knownSize, regByteSize, byteSizeNum, sizeValid };
}
