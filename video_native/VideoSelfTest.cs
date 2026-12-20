// Optional test entry in an isolated diagnostics build only. No capture and no audio.
using InterpolatIt.Core.Gpu;
using InterpolatIt.Core.Inference;
using System.Text.Json;

namespace InterpolatIt.Core.Pipeline;

public static class VideoSelfTest
{
    private const int W=1280, H=720;
    private static unsafe void Upload(GpuDevice gpu, GpuFrame surface, byte[] bgra)
    {
        fixed (byte* ptr = bgra)
        using (gpu.UseContext())
            gpu.Context.UpdateSubresource(surface.Texture,0,null,(nint)ptr,W*4,W*H*4);
    }

    private static int Changes(byte[] reference, byte[] output, int y, int height)
    {
        int offset=W*y*4;
        int end=offset+W*height*4, changes=0;
        for (int i=offset;i<end;i+=4)
            if (reference[i]!=output[i] || reference[i+1]!=output[i+1] || reference[i+2]!=output[i+2])
                changes++;
        return changes;
    }

    private static double Disc(byte[] pixels)
    {
        int count=0;
        double sum=0;
        for(int x=0;x<W;x++)
        {
            int p=(360*W+x)*4;
            if(pixels[p+2]>175 && pixels[p+1]<125 && pixels[p]<190 && pixels[p]>45)
            {
                ++count;
                sum+=x+.5;
            }
        }
        return count>35 ? sum/count : -1;
    }

    private static double TextError(byte[] reference, byte[] output, int y, int height)
    {
        // Align the entire scrolling label with one integer translation.
        // Local stretching and ghosting remain visible to the comparison.
        int stride=W*4, left=W, right=-1;
        int first=y*stride,last=(y+height)*stride;
        for(int i=first;i<last;i+=4)
        {
            if(reference[i+1]<=150 && output[i+1]<=150) continue;
            int col=(i/4)%W;
            left=Math.Min(left,col);
            right=Math.Max(right,col);
        }
        if (right<left) return 0;
        if (left<20 || right>=W-20) return -1;
        double best=100;
        for(int dx=-14;dx<=14;dx++)
        {
            int ink=0, miss=0;
            for(int start=first+left*4;start<last;start+=stride)
            for(int i=start;i<=start+(right-left)*4;i+=4)
            {
                bool a=reference[i+1]>150;
                bool b=output[i+dx*4+1]>150;
                if(a) ++ink;
                if(b) ++ink;
                if(a!=b) ++miss;
            }
            best=Math.Min(best,100.0*miss/Math.Max(1,ink));
        }
        return Math.Round(best,3);
    }

    public static void Test(string models, string model, Stream stream, bool enhance, bool examples, bool compactFlow)
    {
        using var gpu=GpuDevice.Create();
        var backend=EpCatalog.GetBackends().First(b=>b.Id=="dml");
        var net=ModelRegistry.Load(models).Find(model,backend.Precision);
        var (iw,ih)=InferenceSizing.For(W,H,compactFlow ? 832*448 : 1280*704,net.Multiple);
        using var flow=FlowSession.Create(backend,net,iw,ih,new FlowSessionOptions());
        using var calc=new FrameAnalyzer(gpu);
        using var mixer=new Synthesizer(gpu);
        calc.Configure(iw,ih);
        mixer.Configure(iw,ih);
        using var sourceA=new GpuFrame(gpu,W,H);
        using var sourceB=new GpuFrame(gpu,W,H);
        using var result=new GpuFrame(gpu,W,H);
        using var engine=enhance?VideoEnhancer.TryCreate(gpu,out _):null;
        if(enhance)
        {
            if (engine is null) throw new InvalidOperationException("no driver enhancement");
            engine.Configure(W,H,W,H);
            if(!engine.Check().Engaged) throw new InvalidOperationException("driver left pixels unchanged");
        }
        byte[] rawA=new byte[W*H*4], rawB=new byte[W*H*4];
        using var reader=new BinaryReader(stream);
        int pairs=reader.ReadInt32();
        if(pairs<=0 || pairs>200) throw new InvalidDataException();
        for(int j=0;j<pairs;j++)
        {
            int index=reader.ReadInt32();
            stream.ReadExactly(rawA);
            stream.ReadExactly(rawB);
            Upload(gpu,sourceA,rawA);
            Upload(gpu,sourceB,rawB);
            calc.Reset();
            calc.Analyze(sourceA.View,W,H,W,H,flow.NewFrameInput);
            flow.SubmitFrame();
            calc.Analyze(sourceB.View,W,H,W,H,flow.NewFrameInput);
            flow.SubmitFrame();
            mixer.BuildPairMask(sourceA.View,sourceB.View,W,H);
            byte[] a=rawA,b=rawB;
            if(engine is not null)
            {
                engine.Process(sourceA.Texture,sourceA.Texture);
                engine.Process(sourceB.Texture,sourceB.Texture);
                gpu.WaitForGpu();
                a=gpu.ReadBack(sourceA.Texture,W,H);
                b=gpu.ReadBack(sourceB.Texture,W,H);
            }
            double x1=Disc(a), x2=Disc(b);
            foreach (float t in new[]{.25f,.5f,.75f})
            {
                var reference=t<=.5f?a:b;
                var start=System.Diagnostics.Stopwatch.GetTimestamp();
                flow.Run(t);
                var cost=System.Diagnostics.Stopwatch.GetElapsedTime(start).TotalMilliseconds;
                mixer.UploadField(flow.Flow,flow.MaskLogit);
                byte[]? middle=null;
                for(int mode=0;mode<=2;mode++)
                {
                    mixer.Render(sourceA.View,sourceB.View,W,H,W,H,result.Target,mode,t);
                    gpu.WaitForGpu();
                    byte[] output=gpu.ReadBack(result.Texture,W,H);
                    middle ??= output;
                    int bottom=Changes(reference,output,576,144);
                    int top=Changes(reference,output,0,158);
                    int center=Changes(middle,output,170,394);
                    double disc=Disc(output);
                    bool linear=x1>0 && x2>0 && Math.Abs(x2-x1-16)<3;
                    var row=new {
                        index, t, mode, bottom, top, center,
                        x1, x2, disc, linear, cost, delta=Math.Abs(disc-(x1*(1-t)+x2*t)),
                        subtitle=TextError(reference,output,627,60),
                        comment=TextError(reference,output,75,55)
                    };
                    Console.WriteLine(JsonSerializer.Serialize(row));
                    if (examples && t==.5f && (index==89 || index==37 || index==179) && mode!=1)
                    {
                        // Exact rows from the renderer. Serialize only the diagnostic strip.
                        int y=index==37 ? 75 : 635;
                        int length=W*52*4;
                        if (mode==0)
                        {
                            Console.WriteLine(JsonSerializer.Serialize(new {index,stage="a",pixels=Convert.ToBase64String(a,y*W*4,length)}));
                            Console.WriteLine(JsonSerializer.Serialize(new {index,stage="b",pixels=Convert.ToBase64String(b,y*W*4,length)}));
                        }
                        Console.WriteLine(JsonSerializer.Serialize(new {index,stage=mode==0?"all":"guard",pixels=Convert.ToBase64String(output,y*W*4,length)}));
                    }
                }
            }
        }
    }
}
