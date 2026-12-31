certutil -urlcache * delete
if ($LASTEXITCODE -ne 0) { throw 'CRL cache clear failed' }
certutil -verify -urlfetch $RevokedTestCertificate
# 종료 코드와 출력의 실제 폐기 사유를 확인한 뒤 정상 인증서를 별도로 시험한다.
certutil -verify -urlfetch $ValidTestCertificate
if ($LASTEXITCODE -ne 0) { throw 'Valid certificate verification failed' }
