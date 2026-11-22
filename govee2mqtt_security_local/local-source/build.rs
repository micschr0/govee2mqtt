use std::process::Command;

fn watch(path: &str) {
    println!("cargo:rerun-if-changed={path}");
}

fn git(args: &[&str]) -> Option<String> {
    let output = Command::new("git").args(args).output().ok()?;
    output
        .status
        .success()
        .then(|| String::from_utf8_lossy(&output.stdout).trim().to_string())
}

fn main() {
    println!("cargo:rerun-if-env-changed=GOVEE_CI_TAG");
    let ci_tag = if let Ok(env) = std::env::var("GOVEE_CI_TAG") {
        env.trim().to_string()
    } else if let Ok(tag) = std::fs::read_to_string("../SOURCE_TAG") {
        watch("../SOURCE_TAG");
        tag.trim().to_string()
    } else {
        // Watch existing parents so creation of an optional version file is detected.
        watch("..");
        if let Ok(tag) = std::fs::read(".tag") {
            String::from_utf8(tag)
                .unwrap_or_default()
                .trim()
                .to_string()
        } else {
            // Git can depend on arbitrary external configuration; always refresh its fallback.
            watch(&format!(
                "{}/git-version",
                std::env::var("OUT_DIR").unwrap()
            ));
            git(&[
                "-c",
                "core.abbrev=8",
                "show",
                "-s",
                "--format=%cd-%h",
                "--date=format:%Y.%m.%d",
            ])
            .unwrap_or_default()
        }
    };
    println!("cargo:rustc-env=GOVEE_CI_TAG={ci_tag}");
}
