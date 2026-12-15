import React from "react";
import { Layout } from "antd";
import { Header } from "..";

interface MainLayoutProps {
    children: JSX.Element | JSX.Element[];
}

export const MainLayout: React.FC<MainLayoutProps> = ({ children }) => {
    return (
        // min-h-screen, not h-screen: a long page has to grow this box, or the content spills out
        // of it (the grey background stops at one screen) and the Bitmaker rail, sticky inside
        // the same box, scrolls away with it.
        <Layout className="min-h-screen">
            <Header />
            <Layout className="bg-metal p-6">{children}</Layout>
        </Layout>
    );
};
