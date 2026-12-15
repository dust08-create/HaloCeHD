package main

import (
	"context"
	"strings"
	"testing"
)

func TestDelegateBuildGuards(t *testing.T) {
	t.Parallel()
	ctx := context.Background()
	if _, err := delegateBuild(ctx, &Env{}, &flavBuild{}, nil, "k"); err == nil || !strings.Contains(err.Error(), "build cache is off") {
		t.Errorf("nil cache must fail: %v", err)
	}
	if _, err := delegateBuild(ctx, &Env{}, &flavBuild{}, &buildCache{}, ""); err == nil || !strings.Contains(err.Error(), "build cache is off") {
		t.Errorf("empty key must fail: %v", err)
	}
	dir := fixture(t)
	e := &Env{Root: dir}
	if _, err := h7At(ctx, e, "nonexistent-rev"); err == nil || !strings.Contains(err.Error(), "is unknown") {
		t.Errorf("unknown rev must fail: %v", err)
	}
}
