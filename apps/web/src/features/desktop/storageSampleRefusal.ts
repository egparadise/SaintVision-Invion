import { ApiError } from '@/shared/api/client';
import type { StorageLocation } from './fabricControlApi';

/** One check reads this many files, in the order of their location IDs, each up to this size. */
export const SAMPLE_FILES = 32;
export const SAMPLE_FILE_BYTES = 1024 ** 2;

export interface StorageSampleRefusal {
  /** The check may have been recorded although no usable answer arrived. */
  outcomeUnknown: boolean;
  /** This answer refuses the request, but does not tell whether the one before it was recorded. */
  earlierUnknown: boolean;
  /** The Run ended or changed, so the list of usable Runs has to be read again. */
  runChanged: boolean;
  /** The files may be the reason; the catalogue can name them. */
  filesMayBeTooLarge: boolean;
  reason: string;
  /** The server's own code, for the person who has to look it up. */
  code: string | null;
}

const NOT_CONFIGURED = 'Storage sample collection is not configured';

/**
 * `repeated`: the same request had been sent before and its answer was lost. That one may still be
 * running, so a busy Node or lock then says nothing final and the request must be kept.
 */
export function storageSampleRefusal(error: unknown, repeated: boolean): StorageSampleRefusal {
  const base = { outcomeUnknown: false, earlierUnknown: repeated, runChanged: false, filesMayBeTooLarge: false, code: null };
  if (!(error instanceof ApiError)) {
    return { ...base, outcomeUnknown: true, reason: '서버의 답을 받지 못했거나 답의 형식이 맞지 않습니다.' };
  }
  const { code, status, detail } = error.problem;
  const answer = { ...base, code: `${code} (${status})` };
  switch (code) {
    case 'SYS-0001':
      if (detail === NOT_CONFIGURED) return { ...answer, reason: '이 서버에 표본 점검이 설정되지 않았습니다. 다시 눌러도 같으니 운영자에게 서버의 표본 점검 설정을 요청하세요.' };
      return { ...answer, outcomeUnknown: true, reason: '이 서버에 표본 점검이 설정되지 않았거나 일시적인 장애입니다. 응답만으로는 둘을 구분할 수 없습니다.' };
    case 'VERIFY-0030':
      return { ...answer, earlierUnknown: false, filesMayBeTooLarge: true, reason: repeated
        ? '앞서 보낸 요청은 기록되지 않은 채 30초 시한이 지났습니다. 새로 요청하세요.'
        : '점검할 파일 가운데 1 MiB를 넘는 파일이나 쓸 수 없는 경로가 있거나, 노드의 답이 30초 시한 또는 서명 확인을 통과하지 못했습니다.' };
    case 'VERIFY-0031':
      return { ...answer, runChanged: true, reason: '점검하는 사이에 실행이 끝났거나 상태가 바뀌었습니다. 폴더, 파일 목록, 노드 연결이 바뀌어도 거절됩니다. 잠시 뒤 끝나지 않은 실행을 골라 다시 요청하세요.' };
    case 'AUTH-0030':
      return { ...answer, reason: '이 프로젝트에 실행을 요청할 권한이 없거나 프로젝트가 보관 상태입니다.' };
    case 'RES-0004':
      return { ...answer, runChanged: true, reason: '이 폴더를 등록한 사용자만 요청할 수 있습니다. 폴더가 해제됐거나, 등록된 파일이 없거나, 이 프로젝트에 속하지 않은 파일이 섞여 있거나, 고른 실행이 없어도 거절됩니다. 서버는 이 가운데 어느 것인지 알려 주지 않습니다.' };
    case 'NODE-0050':
      return { ...answer, outcomeUnknown: repeated, reason: '노드가 다른 일을 처리하고 있습니다. 잠시 뒤 다시 요청하세요.' };
    case 'RES-0007':
      return { ...answer, outcomeUnknown: repeated, reason: '다른 작업이 같은 자료를 쓰고 있어 점검하지 못했습니다. 잠시 뒤 다시 요청하세요.' };
  }
  if (code.startsWith('NODE-')) {
    return { ...answer, outcomeUnknown: repeated, reason: '노드에서 쓸 수 있는 답을 받지 못했습니다. 노드가 꺼져 있거나, 노드에 이 폴더의 표본 점검이 설정되지 않았을 수 있습니다. 계속되면 운영자에게 확인을 요청하세요.' };
  }
  if (status >= 500 || status === 408 || status === 429 || status < 400) {
    return { ...answer, outcomeUnknown: true, reason: '서버에서 쓸 수 있는 답을 받지 못했습니다.' };
  }
  return { ...answer, reason: detail || '서버가 요청을 받아들이지 않았습니다.' };
}

/** The files that make every check of this folder fail, among those one check reads. */
export function oversizedSamples(locations: StorageLocation[]): StorageLocation[] {
  return locations.slice(0, SAMPLE_FILES).filter((file) => file.byteSize > SAMPLE_FILE_BYTES);
}
