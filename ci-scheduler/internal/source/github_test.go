package source

import (
	"errors"

	"github.com/actions/scaleset"
)

func scalesetConflict() error { return scaleset.ConflictError }

func isConflict(err error) bool { return errors.Is(err, ErrSessionConflict) }
