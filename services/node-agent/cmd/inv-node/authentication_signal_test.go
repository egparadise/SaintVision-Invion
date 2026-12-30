package main

import (
	"context"
	"testing"
)

func TestAuthenticationSignalBoundary(t *testing.T) {
	for i := 0; i < 2000; i++ {
		ctx, cancel := context.WithCancel(context.Background())
		started, release := make(chan struct{}), make(chan struct{})
		stopped := false
		finish := watchAuthentication(ctx, func() {
			close(started)
			<-release
			stopped = true
		})
		sent := make(chan struct{})
		go func() { cancel(); close(sent) }()
		if i == 0 {
			<-started
		}
		close(release)
		finish()
		<-sent
		select {
		case <-started:
			if !stopped {
				t.Fatal("callback outlived authentication")
			}
		default:
			if stopped || i == 0 {
				t.Fatal("unexpected signal disposition")
			}
		}
	}
}
