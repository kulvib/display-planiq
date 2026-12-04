"""Exact pip/distlib headers only: no arbitrary shell parsing or suffix trust."""
import pytest

from clientflow_release import runtime_prepare as runtime


BODY = b"import sys\nfrom clientflow_runtime.status_agent import main\n"


def install_scripts(root, header):
    (root/"bin").mkdir(parents=True)
    for name in runtime.CLIENTFLOW_ENTRYPOINTS:
        path=root/"bin"/name
        path.write_bytes(header+BODY)
        path.chmod(0o755)


@pytest.mark.parametrize("kind",["direct","long","space"])
def test_normalizes_exact_generated_entrypoint(tmp_path,kind):
    release=tmp_path / (("x"*140) if kind=="long" else ("with space" if kind=="space" else "short"))
    root=release/"runtime"
    interpreter=bytes(str(root/"bin/python"),"utf-8")
    if kind=="direct":
        header=b"#!"+interpreter+b"\n"
    else:
        quoted=b'"'+interpreter+b'"' if kind=="space" else interpreter
        header=b"#!/bin/sh\n'''exec' "+quoted+b" \"$0\" \"$@\"\n' '''\n"
    install_scripts(root,header)
    runtime._rewrite_clientflow_entrypoints(root)
    for name in runtime.CLIENTFLOW_ENTRYPOINTS:
        path=root/"bin"/name
        assert path.read_bytes()==b"#!/opt/clientflow/active/runtime/bin/python\n"+BODY
        assert path.stat().st_mode & 0o777==0o755


@pytest.mark.parametrize("kind",["wrong_direct","wrong_wrapper","injected","truncated","shell","argument"])
def test_rejects_noncanonical_generated_entrypoint(tmp_path,kind):
    root=tmp_path/"runtime"
    own=str(root/"bin/python").encode()
    other=b"/tmp/other/runtime/bin/python"
    wrapped=runtime.generated_entrypoint_headers(root/"bin/python")[-1]
    bad={"wrong_direct":b"#!"+other+b"\n",
         "wrong_wrapper":wrapped.replace(own,other),
         "injected":wrapped.replace(b' "$0"',b'; id; "$0"'),
         "truncated":wrapped[:-6],
         "shell":b"#!/bin/sh\n",
         "argument":b"#!"+own+b" -I\n"}[kind]
    install_scripts(root,bad)
    with pytest.raises(runtime.RuntimePreparationError,match="uventet Python"):
        runtime._rewrite_clientflow_entrypoints(root)
    assert (root/"bin"/runtime.CLIENTFLOW_ENTRYPOINTS[0]).read_bytes()==bad+BODY
