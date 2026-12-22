// Command listener keeps runner Pods for the GitHub scale sets of the
// configured repos. See internal/controller for how jobs get slots.
package main

import (
	"context"
	"fmt"
	"os"
	"os/signal"
	"syscall"

	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/rest"

	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/config"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/controller"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/kube"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/nodeusage"
	"github.com/libterty/GH-Self-Runner/ci-scheduler/internal/source"
)

func main() {
	if err := run(); err != nil {
		// The error text never contains the token: see config.ReadToken and source.
		fmt.Fprintln(os.Stderr, "listener:", err)
		os.Exit(1)
	}
}

func run() error {
	cfg, err := config.Load(os.Getenv)
	if err != nil {
		return err
	}
	token, err := config.ReadToken(cfg.TokenFile)
	if err != nil {
		return err
	}
	restCfg, err := rest.InClusterConfig()
	if err != nil {
		return fmt.Errorf("in-cluster config: %w", err)
	}
	cs, err := kubernetes.NewForConfig(restCfg)
	if err != nil {
		return fmt.Errorf("kubernetes client: %w", err)
	}
	owner, _ := os.Hostname()

	log := controller.NewLogger(os.Stdout)
	c, err := controller.New(controller.Config{
		Repos:           cfg.Repos,
		Prefix:          cfg.ScaleSetPrefix,
		Image:           cfg.RunnerImage,
		AppArmorProfile: cfg.AppArmorProfile,
		Owner:           owner,
		MaxWait:         cfg.MaxWait.D(),
		Capacity:        cfg.Capacity(),
		RepoMax:         cfg.RepoCaps(),
	}, controller.Deps{
		Source: source.NewGitHub(token, cfg.GitHubURL, cfg.GitHubAPIURL),
		Pods:   kube.NewPodClient(cs, cfg.Namespace),
		Usage:  nodeusage.New(nodeusage.Config{BaseURL: cfg.KubeletURL, Nodes: nodeusage.KubeNodes{Client: cs}}),
		Log:    log,
	})
	if err != nil {
		return err
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	log.Info("listener_start", "repos", cfg.Repos, "namespace", cfg.Namespace)
	defer log.Info("listener_stop")
	return c.Run(ctx, controller.Intervals{Demand: cfg.DemandInterval.D(), Usage: cfg.UsageInterval.D()})
}
