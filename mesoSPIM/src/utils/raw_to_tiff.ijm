// Convert mesoSPIM RAW stacks (RAW_Writer, *.raw + *.raw_meta.txt) into ImageJ TIFFs.
//
// Interactive: Plugins > Macros > Run..., then pick the input and output folders.
// Headless:    fiji-windows-x64.exe --headless -macro <path>/raw_to_tiff.ijm "input=D:/data/raw output=D:/data/tif"
//              input= may be a folder (all .raw files in it) or one .raw file.
//              From PowerShell wrap it in Start-Process -Wait -NoNewWindow so the log is shown.
//
// A RAW file is little-endian uint16 planes of (x_pixels/bin) rows x (y_pixels/bin) columns
// (checked on a DemoCamera stack: x_pixels 5056, y_pixels 2960 -> 2960 wide, 5056 tall).
// The _meta.txt gives the camera's unbinned size, so the binning
// is worked out from the file size (square binning assumed, as in the Volume Viewer).
// Pixel size (um) and z step are written into the TIFF calibration.

arg = getArgument();
if (arg != "") {
    input = argValue(arg, "input");
    output = argValue(arg, "output");
} else {
    input = getDirectory("Folder with mesoSPIM .raw files");
    output = getDirectory("Folder for the TIFFs");
}
input = replace(input, "\\\\", "/");
if (!File.exists(input)) exit("Input not found: " + input);
if (File.isDirectory(input)) {
    input = slashEnd(input);
    files = getFileList(input);
} else {  // a single .raw file
    files = newArray(File.getName(input));
    input = slashEnd(File.getParent(input));
}
output = slashEnd(output);
File.makeDirectory(output);
setBatchMode(true);

done = 0;
for (i = 0; i < files.length; i++) {
    name = files[i];
    if (!endsWith(toLowerCase(name), ".raw")) continue;
    meta = input + name + "_meta.txt";
    if (!File.exists(meta)) { print("SKIP (no _meta.txt): " + name); continue; }
    text = File.openAsString(meta);
    planes = parseInt(metaValue(text, "z_planes"));
    xpx = parseInt(metaValue(text, "x_pixels"));
    ypx = parseInt(metaValue(text, "y_pixels"));
    px = parseFloat(metaValue(text, "Pixelsize in um"));
    dz = abs(parseFloat(metaValue(text, "z_stepsize")));
    if (isNaN(planes) || isNaN(xpx) || isNaN(ypx) || planes < 1) { print("SKIP (meta incomplete): " + name); continue; }

    voxels = File.length(input + name) / 2;
    bin = round(sqrt(xpx * ypx * planes / voxels));
    // Frames are stored turned a quarter: a row is y_pixels long (as in the Volume Viewer).
    w = floor(ypx / bin);
    h = floor(xpx / bin);
    if (bin < 1 || w * h * planes != voxels) {
        print("SKIP (file size " + voxels + " voxels does not fit meta " + xpx + "x" + ypx + "x" + planes + "): " + name);
        continue;
    }

    // ponytail: loads the whole stack into RAM; tick "virtual" here if stacks outgrow memory.
    run("Raw...", "open=[" + input + name + "] image=[16-bit Unsigned] width=" + w + " height=" + h
        + " offset=0 number=" + planes + " gap=0 little-endian");
    if (isNaN(px)) px = 1;
    if (isNaN(dz) || dz == 0) dz = px;
    run("Properties...", "channels=1 slices=" + planes + " frames=1 pixel_width=" + px
        + " pixel_height=" + px + " voxel_depth=" + dz + " unit=micron");
    out = output + substring(name, 0, lengthOf(name) - 4) + ".tif";
    saveAs("Tiff", out);
    close();
    print("OK " + name + " -> " + out + " (" + w + "x" + h + "x" + planes + ", bin " + bin + ")");
    done++;
}
print("Converted " + done + " file(s).");

function metaValue(text, key) {
    lines = split(text, "\n");
    for (j = 0; j < lines.length; j++) {
        line = String.trim(lines[j]);
        if (startsWith(line, "[" + key + "]"))
            return String.trim(substring(line, lengthOf(key) + 2));
    }
    return "NaN";
}

// "input=<path> output=<path>"; paths may contain spaces.
function argValue(arg, key) {
    a = indexOf(arg, "input=");
    b = indexOf(arg, " output=");
    if (a < 0 || b < 0) exit("Arguments must be: input=<folder> output=<folder>");
    if (key == "input") return String.trim(substring(arg, a + 6, b));
    return String.trim(substring(arg, b + 8));
}

function slashEnd(p) {
    p = replace(p, "\\\\", "/");
    if (!endsWith(p, "/")) p = p + "/";
    return p;
}
