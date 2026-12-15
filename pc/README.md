# pc

The folder the PC serves as `/pc` to the MiniCPU (prototype 45 and the simulator):

    .venv\Scripts\python.exe 45.fpga-cpu-sd\monitor.py input --fs pc --run
    tools\sim-cpu.ps1 ... --serial-fs pc

The mini-shell runs the `.APP` files in it with Enter. The binaries are not in git: `sync.ps1` builds
them (from `46.mini-shell\apps` for now) into `demos\`. Programs for other boards (the 3D
sketches of `39.mini-gl`, for the CPU+GPU of 36/37) do not belong here: they would not run on the 45.
