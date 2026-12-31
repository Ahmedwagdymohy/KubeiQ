// kubeiq is the command line for a KubeiQ server: it starts an investigation and prints the root
// cause, the evidence and the fix. Named kubectl-kubeiq it is a kubectl plugin
// (`kubectl kubeiq diagnose deploy/api`). `kubeiq local` runs KubeiQ on this machine.
//
// Standard library only, like the KubeiQ Agent (ADR 0045).
package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
)

// Set by the release build: -ldflags "-X main.version=0.7.0".
var version = "dev"

// Exit codes. Scripts rely on them: 1 means "the scan worked and found problems".
const (
	exitOK       = 0
	exitProblems = 1
	exitError    = 2
)

// errProblems is returned by a diagnosis that found something. It prints nothing more.
var errProblems = errors.New("problems found")

// app holds what a command needs from the outside, so tests can replace all of it.
type app struct {
	name   string // how the user called us: "kubeiq" or "kubectl kubeiq"
	stdin  io.Reader
	stdout io.Writer
	stderr io.Writer
	env    func(string) string
	// configDir is where the config file and the local install live.
	configDir func() (string, error)
	runner    runner
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	a := &app{
		name:      programName(os.Args[0]),
		stdin:     os.Stdin,
		stdout:    os.Stdout,
		stderr:    os.Stderr,
		env:       os.Getenv,
		configDir: defaultConfigDir,
		runner:    execRunner{},
	}
	os.Exit(a.run(ctx, os.Args[1:]))
}

// programName is "kubectl kubeiq" when kubectl started us as a plugin.
func programName(arg0 string) string {
	base := strings.TrimSuffix(filepath.Base(arg0), ".exe")
	if strings.HasPrefix(base, "kubectl-") {
		return "kubectl " + strings.ReplaceAll(strings.TrimPrefix(base, "kubectl-"), "_", "-")
	}
	return "kubeiq"
}

func (a *app) run(ctx context.Context, args []string) int {
	if len(args) == 0 {
		a.usage(a.stderr)
		return exitError
	}
	var err error
	switch args[0] {
	case "diagnose":
		err = a.diagnose(ctx, args[1:])
	case "clusters":
		err = a.clusters(ctx, args[1:])
	case "login":
		err = a.login(ctx, args[1:])
	case "logout":
		err = a.logout()
	case "local":
		err = a.local(ctx, args[1:])
	case "version", "--version":
		fmt.Fprintf(a.stdout, "kubeiq %s\n", version)
	case "help", "-h", "--help":
		a.usage(a.stdout)
	default:
		fmt.Fprintf(a.stderr, "%s: unknown command %q\n\n", a.name, args[0])
		a.usage(a.stderr)
		return exitError
	}
	switch {
	case err == nil:
		return exitOK
	case errors.Is(err, errProblems):
		return exitProblems
	case errors.Is(err, errHelp):
		return exitOK
	default:
		// The server's own words may be in it, and those may come out of a cluster.
		fmt.Fprintf(a.stderr, "%s: %s\n", a.name, oneLine(err.Error()))
		return exitError
	}
}

func (a *app) usage(w io.Writer) {
	fmt.Fprintf(w, `Find what is broken in a Kubernetes cluster, why, and the fix.

Usage:
  %[1]s diagnose [kind/name] [-n namespace] [--cluster name] [-o json]
  %[1]s clusters
  %[1]s login --url https://kubeiq.example.com
  %[1]s logout
  %[1]s local [start|stop|status|password|remove]   (preview)
  %[1]s version

Examples:
  %[1]s diagnose                      every namespace you may read
  %[1]s diagnose -n shop              one namespace
  %[1]s diagnose deploy/api -n shop   one workload

diagnose exits with 0 when nothing is wrong, 1 when it found problems, and 2 when it could not
run, could not read everything, or the object you named does not exist.

Environment:
  KUBEIQ_URL, KUBEIQ_TOKEN   the server and an API token, instead of "login"
  KUBEIQ_CLUSTER             the cluster to use when --cluster is not given
  KUBEIQ_CA_BUNDLE           a PEM file, for a server behind a private certificate authority
`, a.name)
}
