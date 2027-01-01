import { useEffect, useState } from 'react';
import { readApprovalMode, useApprovalModeFailure, useApprovalModeReading, useApprovalModeUnread } from '@/shared/api/approvalMode';
import { Button } from '@/shared/ui/Button';

/** Why nothing can be approved yet, on every screen of the portal. Gone as soon as the mode is read. */
export function ApprovalModeNotice() {
  const unread = useApprovalModeUnread();
  const failure = useApprovalModeFailure();
  const reading = useApprovalModeReading();
  const [slow, setSlow] = useState(false);
  useEffect(() => { // An answer that comes at once moves nothing on the screen.
    if (!unread) return undefined;
    const timer = setTimeout(() => setSlow(true), 1000);
    return () => { clearTimeout(timer); setSlow(false); };
  }, [unread]);
  if (!unread || !(failure || slow)) return null;
  return <div className="approval-mode-notice" data-testid="approval-mode-notice">
    {failure ? <p role="alert" data-testid="approval-mode-failure">
      승인 방식을 읽지 못해 승인 단추를 막아 두었습니다. {failure} 잠시 뒤 저절로 다시 읽습니다.
    </p> : <p role="status">승인 방식을 읽고 있습니다. 읽을 때까지 승인 단추를 막아 둡니다.</p>}
    {failure && <Retry reading={reading} id="approval-mode-retry" />}
  </div>;
}

/** Beside what waits for the mode. It says why by itself: in the Web Desktop there is no notice above the windows. */
export function ApprovalModeHold() {
  const unread = useApprovalModeUnread();
  const failure = useApprovalModeFailure();
  const reading = useApprovalModeReading();
  if (!unread) return null;
  return <div className="approval-mode-hold" data-testid="approval-mode-hold">
    <p role="status">{failure ? `승인 방식을 읽지 못해 아직 승인할 수 없습니다. ${failure} 잠시 뒤 저절로 다시 읽습니다.` : '승인 방식을 확인할 때까지 승인할 수 없습니다.'}</p>
    {failure && <Retry reading={reading} id="approval-mode-hold-retry" />}
  </div>;
}

function Retry({ reading, id }: { reading: boolean; id: string }) {
  return <Button size="sm" variant="secondary" data-testid={id} onClick={() => void readApprovalMode().catch(() => { /* The words beside it say why. */ })}>
    {reading ? '다시 읽는 중' : '다시 시도'}</Button>;
}
