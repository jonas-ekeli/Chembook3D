#!/bin/sh
# Chembook3D standard input builder for Saga node jobs (D279g). The helper calls it as
#   BUILDER JOB_FILE NAME.xyz nosub
# in a fresh attempt folder, with CHEMBOOK_CHARGE and CHEMBOOK_MULTIPLICITY set, and reads
# NAME.inp. It runs AutoCompChem's PrepareInputGaussian task on the job-details file and the
# XYZ; the layout of the input comes from the job-details file. Copy this file outside the
# pilot, set the AUTOCOMPCHEM line, make it executable and enroll it:
#   python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-builder /path/to/saga_build_input.sh
set -eu
AUTOCOMPCHEM="autocompchem"   # how to start AutoCompChem on Saga, for example its full path
"$AUTOCOMPCHEM" -t PrepareInputGaussian --jobDetailsFile "$1" --inputGeometriesFile "$2" \
  --charge "$CHEMBOOK_CHARGE" --spin_multiplicity "$CHEMBOOK_MULTIPLICITY" \
  --pathnameOutput "${2%.xyz}.inp"
