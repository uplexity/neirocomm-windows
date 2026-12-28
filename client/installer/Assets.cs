using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.Resources;

// Packaging utility only. All assets are offline copies of the web platform's.
internal static class Assets {
    static void Main(string[] args) {
        if (args[0] == "--icon") {
            using (Image logo = Image.FromFile("assets/logo-black.png")) Icon(logo, args[1]);
            return;
        }
        using (var writer = new ResourceWriter(args[0])) {
            foreach (var name in new[] { "body.ttf", "heading.ttf", "logo-black.png", "OFL.txt" })
                writer.AddResource("assets/" + name.ToLowerInvariant(), File.OpenRead("assets/" + name), true);
        }
    }

    // Keep the platform logo's alpha mask, including the gap between the
    // two halves. A narrow grey inner edge keeps white visible in Explorer.
    static Bitmap Mark(Bitmap logo, int size) {
        int w=logo.Width, h=logo.Height;
        var mark=new Bitmap(w,h,PixelFormat.Format32bppArgb);
        int inset=Math.Max(2,(int)Math.Round(w*0.8/size));
        for(int y=0;y<h;y++)for(int x=0;x<w;x++) {
            int a=logo.GetPixel(x,y).A;
            if(a==0)continue;
            int inner=Math.Min(Math.Min(logo.GetPixel(Math.Max(0,x-inset),y).A,
                                        logo.GetPixel(Math.Min(w-1,x+inset),y).A),
                               Math.Min(logo.GetPixel(x,Math.Max(0,y-inset)).A,
                                        logo.GetPixel(x,Math.Min(h-1,y+inset)).A));
            int grey=93+162*inner/255;
            mark.SetPixel(x,y,Color.FromArgb(a,grey,grey,grey));
        }
        return mark;
    }

    // Explorer may request a legacy mask separately from the true-colour icon.
    // Store it alongside the 32-bit BGRA pixels for every non-jumbo size.
    static byte[] ShellImage(Bitmap image) {
        int size = image.Width, stride = ((size+31)/32)*4;
        using (var stream = new MemoryStream())
        using (var output = new BinaryWriter(stream)) {
            output.Write(40); output.Write(size); output.Write(2*size);
            output.Write((ushort)1); output.Write((ushort)32);
            output.Write(0); output.Write(size*size*4);
            for (int i=0;i<4;i++) output.Write(0);
            var mask = new byte[stride*size];
            for (int row=0;row<size;row++) {
                for (int x=0;x<size;x++) {
                    var pixel = image.GetPixel(x,size-1-row);
                    output.Write(pixel.A==0 ? 0 : pixel.ToArgb());
                    if (pixel.A==0) mask[row*stride+x/8] |= (byte)(128>>(x%8));
                }
            }
            output.Write(mask);
            return stream.ToArray();
        }
    }

    static void Icon(Image logo, string destination) {
        int[] sizes = { 16, 20, 24, 32, 40, 48, 64, 128, 256 };
        var images = new List<byte[]>();
        foreach (int size in sizes) {
            using (var mark = Mark((Bitmap)logo,size))
            using (var icon = new Bitmap(size,size,PixelFormat.Format32bppArgb))
            using (var g = Graphics.FromImage(icon))
            using (var buf = new MemoryStream()) {
                g.CompositingMode = CompositingMode.SourceCopy;
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                g.DrawImage(mark,new Rectangle(0,0,size,size),0,0,mark.Width,mark.Height,GraphicsUnit.Pixel);
                if (size==256) {
                    icon.Save(buf,ImageFormat.Png);
                    images.Add(buf.ToArray());
                } else images.Add(ShellImage(icon));
            }
        }
        using (var output = new BinaryWriter(File.Create(destination))) {
            output.Write((short)0);
            output.Write((short)1);
            output.Write((short)sizes.Length);
            int start = 6+16*sizes.Length;
            for (int i=0;i<sizes.Length;i++) {
                output.Write((byte)sizes[i]); output.Write((byte)sizes[i]);
                output.Write((short)0); output.Write((short)1); output.Write((short)32);
                output.Write(images[i].Length); output.Write(start);
                start+=images[i].Length;
            }
            foreach (byte[] data in images) output.Write(data);
        }
    }
}
