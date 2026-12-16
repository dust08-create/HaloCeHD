package main

import (
	"maps"
	"slices"
)

// Shared helpers of the checks that judge a set of findings.

func sortedStrKeys[V any](m map[string]V) []string { return slices.Sorted(maps.Keys(m)) }
