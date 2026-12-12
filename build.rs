use std::{env, fs, path::PathBuf};
fn main() {
    let file = "include/ReverseMolten/Ops.inc";
    println!("cargo:rerun-if-changed={file}");
    let mut source = String::from("#[derive(Clone,Copy,Debug)] enum Op {\n");
    let mut cases = String::new();
    for line in fs::read_to_string(file).unwrap().lines() {
        let (name, id) = line
            .strip_prefix("RM_OP(")
            .unwrap()
            .strip_suffix(')')
            .unwrap()
            .split_once(", ")
            .unwrap();
        source += &format!("{name} = {id},\n");
        cases += &format!("{id} => Ok(Op::{name}),\n");
    }
    source += "}\nfn opcode(id:u32)->Result<Op>{match id {\n";
    source += &cases;
    source += "_=>Err(format!(\"unknown opcode {id}\"))}}\n";
    fs::write(
        PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("ops.rs"),
        source,
    )
    .unwrap();
}
