import BrandMark from "@/app/components/BrandMark";
import BottomNavigation from "@/app/components/BottomNavigation";
import MobilePageContainer from "@/app/components/MobilePageContainer";
import RetrievalHistoryPage from "@/app/(claimant)/history/_components/RetrievalHistoryPage";

export default function Page() {
  return <MobilePageContainer>
    <header className="client-header absolute z-30 flex h-[82px] w-full items-center bg-transparent px-[21px]"><BrandMark /></header>
    <div className="flex-1"><RetrievalHistoryPage /></div>
    <BottomNavigation />
  </MobilePageContainer>;
}
