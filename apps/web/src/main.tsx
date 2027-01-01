import React from 'react';
import ReactDOM from 'react-dom/client';
import { App } from '@/app/App';
import './index.css';
import { isDraftReturn } from '@/features/auth/session';
import { dropUnfinishedApprovalLogin, isApprovalCallback } from '@/features/auth/approvalLogin';
import { ApprovalCallback } from '@/features/auth/ApprovalCallback';

const rootElement = document.getElementById('root');
if (!rootElement) {
  throw new Error('Root element #root was not found in the DOM.');
}

if (!isApprovalCallback()) dropUnfinishedApprovalLogin();

ReactDOM.createRoot(rootElement).render(
  <React.StrictMode>
    {isApprovalCallback() ? <ApprovalCallback /> : isDraftReturn() ? <p>원래 탭에서 로그인을 확인하고 있습니다.</p> : <App />}
  </React.StrictMode>
);

// Register Service Worker for air-gapped intranet offline support
if ('serviceWorker' in navigator && process.env.NODE_ENV === 'production') {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch((err) => {
      console.warn('Service worker registration failed:', err);
    });
  });
}

