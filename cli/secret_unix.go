//go:build !windows

package main

import (
	"io"
	"os"
	"os/exec"
)

// readSecret reads one line without showing it, when the input is a terminal. It asks stty,
// which every Unix has, so the CLI stays free of dependencies.
func readSecret(r io.Reader) (string, error) {
	file, ok := r.(*os.File)
	if !ok {
		return readLine(r)
	}
	info, err := file.Stat()
	if err != nil || info.Mode()&os.ModeCharDevice == 0 {
		return readLine(r)
	}
	stty := func(arg string) error {
		cmd := exec.Command("stty", arg)
		cmd.Stdin = file
		return cmd.Run()
	}
	if stty("-echo") == nil {
		defer stty("echo") //nolint:errcheck // nothing to do when the terminal is gone
	}
	return readLine(r)
}
