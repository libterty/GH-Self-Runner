package controller

import (
	"crypto/rand"
	"encoding/hex"
)

// randomName returns "<scaleSet>-<5 hex>". Scale set names are validated to
// leave room, and Pod names only need to be DNS labels.
func randomName(scaleSet string) string {
	var b [3]byte
	_, _ = rand.Read(b[:])
	return scaleSet + "-" + hex.EncodeToString(b[:])[:5]
}
