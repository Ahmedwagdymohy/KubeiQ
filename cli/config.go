package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
)

// config is what "login" saves. The file is readable by its owner only.
type config struct {
	URL   string `json:"url"`
	Token string `json:"token"`
}

func defaultConfigDir() (string, error) {
	if dir := os.Getenv("KUBEIQ_CONFIG_DIR"); dir != "" {
		return dir, nil
	}
	base, err := os.UserConfigDir()
	if err != nil {
		return "", fmt.Errorf("cannot find your config folder (set KUBEIQ_CONFIG_DIR): %w", err)
	}
	return filepath.Join(base, "kubeiq"), nil
}

func (a *app) configPath() (string, error) {
	dir, err := a.configDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, "config.json"), nil
}

func (a *app) loadConfig() (config, error) {
	var c config
	path, err := a.configPath()
	if err != nil {
		return c, err
	}
	data, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return c, nil
	}
	if err != nil {
		return c, err
	}
	if err := json.Unmarshal(data, &c); err != nil {
		return c, fmt.Errorf("%s is not valid: %w", path, err)
	}
	return c, nil
}

func (a *app) saveConfig(c config) error {
	path, err := a.configPath()
	if err != nil {
		return err
	}
	data, err := json.MarshalIndent(c, "", "  ")
	if err != nil {
		return err
	}
	return writePrivate(path, append(data, '\n'))
}

// writePrivate writes a file only its owner can read, also when it already existed with wider
// permissions. It is written beside the target and renamed, so a crash leaves the old file.
func writePrivate(path string, data []byte) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".tmp-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if err := tmp.Chmod(0o600); err != nil {
		tmp.Close()
		return err
	}
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), path)
}

// connection is the server to talk to and the token to use. The environment wins over the saved
// login, which wins over a KubeiQ started with "local".
func (a *app) connection() (config, error) {
	saved, err := a.loadConfig()
	if err != nil {
		return saved, err
	}
	c := config{URL: a.env("KUBEIQ_URL"), Token: a.env("KUBEIQ_TOKEN")}
	if c.URL == "" && c.Token == "" && saved.URL == "" {
		if state, err := a.loadLocal(); err == nil && state != nil {
			return config{URL: state.url(), Token: state.MasterKey}, nil
		}
	}
	if c.URL == "" {
		c.URL = saved.URL
	}
	if c.Token == "" {
		// A saved token is for the server it was saved with, and for no other address.
		if saved.Token != "" && strings.TrimRight(c.URL, "/") != strings.TrimRight(saved.URL, "/") {
			return c, fmt.Errorf(
				"KUBEIQ_URL is %s, and your saved login is for %s. Set KUBEIQ_TOKEN for that server, or run \"%s login --url %s\"",
				c.URL, saved.URL, a.name, c.URL,
			)
		}
		c.Token = saved.Token
	}
	c.URL = strings.TrimRight(c.URL, "/")
	if c.URL == "" || c.Token == "" {
		return c, fmt.Errorf(
			"not connected to a KubeiQ server. Run \"%[1]s login --url <address>\", or \"%[1]s local\" to start one here",
			a.name,
		)
	}
	return c, nil
}
