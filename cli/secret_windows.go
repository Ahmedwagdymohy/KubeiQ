//go:build windows

package main

import "io"

// readSecret reads one line. On Windows the token shows while it is pasted; use --token-file
// to avoid that.
func readSecret(r io.Reader) (string, error) { return readLine(r) }
