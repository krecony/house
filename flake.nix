{
  description = "Housing Webscraper flake";

  inputs.pyproject-nix.url = "github:pyproject-nix/pyproject.nix";
  inputs.pyproject-nix.inputs.nixpkgs.follows = "nixpkgs";

  outputs =
    { nixpkgs, pyproject-nix, ... }:
    let
      project = pyproject-nix.lib.project.loadPyproject {
        projectRoot = ./.;
      };
      pkgs = nixpkgs.legacyPackages.x86_64-linux;
      python = pkgs.python3;

    in
    {
      devShells.x86_64-linux.default =
        let
          arg = project.renderers.withPackages { inherit python; };
          pythonEnv = python.withPackages arg;

        in
        pkgs.mkShell { 
            packages = [ pythonEnv ]; 
            shellHook = ''
              VENV=.venv

              if test ! -d $VENV; then
                ${pythonEnv}/bin/python -m venv $VENV
              fi

              source ./$VENV/bin/activate
              export PYTHONPATH=`pwd`/src:`pwd`/$VENV/${pythonEnv.sitePackages}/:$PYTHONPATH
              ln -sf ${pythonEnv}/lib/python3.13/site-packages/* ./.venv/lib/python3.13/site-packages
            '';
        };
    };
}
