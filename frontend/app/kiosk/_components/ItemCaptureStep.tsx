"use client";

import { useEffect, useState } from "react";
import Image from "next/image";
import Button from "@/app/components/Button";
import Icon from "@/app/components/Icon";
import { useKiosk } from "../_hooks/useKioskFlow";
import useCameraCapture from "../_hooks/useCameraCapture";
import FlowHeading from "./FlowHeading";
import KioskIllustration from "./KioskIllustration";

type CaptureMode = "camera" | "review";

export default function ItemCaptureStep({ side }: { side: 1 | 2 }) {
  const kiosk = useKiosk();
  const kind = side === 1 ? "front" : "back";
  const image = kiosk.state.images[kind];
  const { videoRef, canvasRef, status, error: cameraError, start, stop, capture } = useCameraCapture();
  const [mode, setMode] = useState<CaptureMode>("camera");
  const [captureError, setCaptureError] = useState<string | null>(null);
  const [capturing, setCapturing] = useState(false);

  useEffect(() => {
    const timer = window.setTimeout(() => { void start(); }, 0);
    return () => window.clearTimeout(timer);
  }, [side, start]);
  useEffect(() => { if (kiosk.state.modal) stop(); }, [kiosk.state.modal, stop]);
  useEffect(() => {
    if (status === "error") kiosk.setCaptureLightFault(true);
    else if (status === "live") kiosk.setCaptureLightFault(false);
  }, [status, kiosk.setCaptureLightFault]);

  function startCamera() { setCaptureError(null); setMode("camera"); void start(); }
  async function takePhoto() {
    if (capturing) return;
    setCapturing(true); setCaptureError(null);
    try { const file = await capture(kind); kiosk.selectFile(kind, file); setMode("review"); }
    catch (cause) { setCaptureError(cause instanceof Error ? cause.message : "Capture failed. Try again."); }
    finally { setCapturing(false); }
  }

  const isLive = mode === "camera" && status === "live";
  const showPhoto = mode === "review" && image;
  const visibleError = captureError || (mode === "camera" ? cameraError : null) || kiosk.state.error;
  const first = side === 1;
  const title = mode === "review" ? first ? "Main photo captured" : "Second angle captured" : first ? "Take the main photo" : "Show another side";
  const subtitle = mode === "review" ? "Make sure the item is clear." : first ? "Show the entire item inside the frame." : "Turn or flip the same item before taking the photo.";
  const firstPhoto = kiosk.state.images.front;

  return <><FlowHeading flow="found" current={1} compact title={title} subtitle={subtitle}/>
    <div className="kiosk-grid kiosk-photo-grid">
      <section className="kiosk-card kiosk-capture-card">
        <div className="kiosk-capture-preview">
          <video ref={videoRef} autoPlay muted playsInline aria-label={`${first ? "Main view" : "Second angle"} camera preview`} className={isLive ? "block" : "hidden"}/>
          {isLive && <div className={`kiosk-photo-frame ${first ? "" : "kiosk-photo-frame-angle"}`} aria-hidden="true"><i/><i/><i/><i/></div>}
          {showPhoto ? <Image src={image} alt={first ? "Captured main view" : "Captured second angle"} fill unoptimized sizes="(max-width:900px) 55vw, 650px" className="object-contain"/> : !isLive && <div className="kiosk-camera-placeholder"><Icon name="camera" size={48}/><p>{status === "requesting" ? "Starting camera…" : status === "error" ? "Camera unavailable" : "Place your item inside the frame"}</p></div>}
          <span className="kiosk-photo-label">{showPhoto ? "✓ Photo captured" : first ? "Main view" : "Second angle"}</span>
        </div><canvas ref={canvasRef} className="hidden" aria-hidden="true"/>
      </section>
      <section className="kiosk-card kiosk-photo-guide" data-angle={first ? "main" : "second"}>
        <div className="kiosk-photo-steps" aria-label="Photo progress"><span data-current={first}>1 · Main view</span><span data-current={!first}>2 · Second angle</span></div>
        <div className="kiosk-photo-instruction">
          {first ? <KioskIllustration kind={mode === "review" ? "check" : "main"} className="kiosk-perspective-art"/> : <div className="kiosk-angle-comparison">{firstPhoto && <div className="kiosk-first-thumbnail"><div><Image src={firstPhoto} fill unoptimized alt="Your first photo" sizes="120px" className="object-contain"/></div><span>First photo</span></div>}<KioskIllustration kind={mode === "review" ? "check" : "angle"} className="kiosk-perspective-art"/></div>}
          <h2>{mode === "review" ? first ? "Next: turn the item" : "Ready to review?" : first ? "Show the full item" : "Rotate or flip it"}</h2>
          <p>{mode === "review" ? first ? "We'll take a different view next." : "Both photos should show the same item." : first ? "Show its shape and identifying marks. Remove your hands." : "Show a different side, not the same picture. Remove your hands."}</p>
        </div>
        {visibleError && <p role="alert" className="kiosk-notice">{cameraError ? "The camera isn't available. Try again or ask staff for help." : "The photo couldn't be captured. Please try again."}</p>}
        <div className="kiosk-photo-actions">
          {mode === "camera" && status === "live" && <Button type="button" disabled={capturing} onClick={() => void takePhoto()} className="kiosk-button kiosk-button-primary"><Icon name="camera" size={24}/>{capturing ? "Taking photo…" : first ? "Take main photo" : "Take second angle"}</Button>}
          {mode === "camera" && status !== "live" && status !== "requesting" && <Button type="button" onClick={startCamera} className="kiosk-button kiosk-button-primary">Try camera again</Button>}
          {mode === "review" && <><Button type="button" onClick={() => { stop(); kiosk.acceptSide(kind); }} className="kiosk-button kiosk-button-primary">{first ? kiosk.state.images.back ? "Continue to review" : "Continue to second angle →" : "Review both photos →"}</Button><Button type="button" variant="outline" onClick={startCamera} className="kiosk-button">Retake photo</Button></>}
          {mode !== "review" && <Button type="button" variant="outline" onClick={kiosk.requestCancel} className="kiosk-button">Cancel</Button>}
        </div>
      </section>
    </div></>;
}
