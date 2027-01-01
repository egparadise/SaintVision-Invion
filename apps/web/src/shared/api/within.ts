export class NoAnswerError extends Error {}

/** The answer, or an error once it has taken too long. An answer that comes later reaches nobody. */
export async function within<T>(answer: Promise<T>, seconds: number): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const late = new Promise<never>((_, fail) => {
    timer = setTimeout(() => fail(new NoAnswerError(`${seconds}초 동안 서버의 응답이 없었습니다.`)), seconds * 1000);
  });
  try {
    return await Promise.race([answer, late]);
  } finally {
    clearTimeout(timer);
  }
}
