use std::{env, fs::File, io::{self, BufReader, BufWriter, Write}};
fn copy() -> io::Result<()> {
    let args: Vec<_> = env::args_os().collect();
    if args.len() != 3 { return Err(io::Error::new(io::ErrorKind::InvalidInput,"expected source and temporary destination")); }
    let mut input = BufReader::with_capacity(1024*1024, File::open(&args[1])?);
    let mut output = BufWriter::with_capacity(1024*1024, File::create(&args[2])?);
    io::copy(&mut input, &mut output)?;
    output.flush()?;
    output.get_ref().sync_all()
}
fn main() { if let Err(err)=copy() { eprintln!("{err}"); std::process::exit(1); } }
