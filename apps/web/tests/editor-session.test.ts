import { describe, it, expect } from 'vitest';
import {
  computeSha256,
  computeDiff,
} from '../src/features/editor/diffEngine';

describe('S06-FE: Workspace diff', () => {
  describe('Diff Engine & ETag Integrity', () => {
    it('generates deterministic SHA-256 ETag and accurate line-by-line diff', () => {
      const original = 'line 1\nline 2\nline 3\n';
      const modified = 'line 1\nline 2 modified\nline 3\nline 4 added\n';

      const origEtag = computeSha256(original);
      const modEtag = computeSha256(modified);

      expect(origEtag).toHaveLength(64);
      expect(modEtag).toHaveLength(64);
      expect(origEtag).not.toBe(modEtag);

      const diff = computeDiff('src/app.ts', original, modified);
      expect(diff.path).toBe('src/app.ts');
      expect(diff.originalEtag).toBe(origEtag);
      expect(diff.modifiedEtag).toBe(modEtag);
      expect(diff.additionsCount).toBeGreaterThan(0);
      expect(diff.deletionsCount).toBeGreaterThan(0);

      // Check line markers
      const addedLines = diff.lines.filter((l) => l.type === 'added');
      const removedLines = diff.lines.filter((l) => l.type === 'removed');
      const unchangedLines = diff.lines.filter((l) => l.type === 'unchanged');

      expect(addedLines.length).toBe(diff.additionsCount);
      expect(removedLines.length).toBe(diff.deletionsCount);
      expect(unchangedLines.length).toBeGreaterThan(0);
    });

    it('returns zero additions and deletions when content is unchanged', () => {
      const content = 'const x = 42;\nconsole.log(x);\n';
      const diff = computeDiff('src/math.ts', content, content);

      expect(diff.additionsCount).toBe(0);
      expect(diff.deletionsCount).toBe(0);
      expect(diff.lines.every((l) => l.type === 'unchanged')).toBe(true);
      expect(diff.originalEtag).toBe(diff.modifiedEtag);
    });
  });
});
